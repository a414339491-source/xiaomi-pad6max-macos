/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* yudi-sleepd: unified root LaunchDaemon for Xiaomi Pad 6 Max 14 (yudi / SM8475).
 *
 * Combines two complementary low-power / reliability guards in one zero-bloat daemon:
 *   1. Auto s2idle sleep (adapted from OPPO-Pad-Mini opd-sleepd.c):
 *      Waits inside the kernel via `kern.yudi.screen_wait` (zero polling) until
 *      the display turns off, honors power assertions (`IOPMCopyAssertionsByProcess`),
 *      battery-only default, USB host device guard, and kernel readiness (`kern.yudi.sleep_status`
 *      starting with "stage=2 "), then invokes `IOPMSleepSystem`.
 *   2. UID 0 lock-screen `audiomxd` spin guard (`yudi_audio_spin_guard.h`):
 *      Guards `audiomxd` (UID 202) against macOS's lock-screen 0ms-backoff spin bug using
 *      `SCDynamicStoreCopyConsoleUser`, strict `comm` + `proc_pidpath` identity checks,
 *      50 ms/s breath windows, startup self-heal, pre-sleep `SIGCONT` (avoiding 30 s
 *      media-player sleep hangs), and fail-safe `SIGCONT` on unlock or daemon exit.
 *
 * Build:
 *   clang -O2 -Wall -Wextra -Werror -target arm64-apple-macos15.0 \
 *     -framework IOKit -framework CoreFoundation -framework SystemConfiguration \
 *     tools/yudi-sleepd.c -o yudi-sleepd
 */
#include <CoreFoundation/CoreFoundation.h>
#include <IOKit/IOKitLib.h>
#include <IOKit/ps/IOPSKeys.h>
#include <IOKit/ps/IOPowerSources.h>
#include <IOKit/pwr_mgt/IOPMLib.h>
#include <SystemConfiguration/SystemConfiguration.h>
#include <errno.h>
#include <libproc.h>
#include <mach/mach_time.h>
#include <pthread.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/proc.h>
#include <sys/sysctl.h>
#include <time.h>
#include <unistd.h>

#include "yudi_audio_spin_guard.h"

static volatile sig_atomic_t gStop = 0;
static pthread_mutex_t gAudioMu = PTHREAD_MUTEX_INITIALIZER;
static yudi_asg_state_t gAudioState;
static mach_timebase_info_data_t gTimebase = {1, 1};
static int gDryRun = 0;

static void onSignal(int sig) {
    (void)sig;
    gStop = 1;
}

static void say(const char *what, const char *detail) {
    static pthread_mutex_t logMu = PTHREAD_MUTEX_INITIALIZER;
    static char last[256];
    char line[256];
    snprintf(line, sizeof(line), "%s%s%s", what, (detail && detail[0]) ? ": " : "", detail ? detail : "");
    pthread_mutex_lock(&logMu);
    if (strcmp(line, last) != 0) {
        strlcpy(last, line, sizeof(last));
        char at[32];
        const time_t now = time(NULL);
        struct tm tm;
        strftime(at, sizeof(at), "%m-%d %H:%M:%S", localtime_r(&now, &tm));
        printf("%s %s\n", at, line);
        fflush(stdout);
        if (ftello(stdout) > 512 * 1024) {
            rewind(stdout);
            (void)ftruncate(fileno(stdout), 0);
        }
    }
    pthread_mutex_unlock(&logMu);
}

static uint64_t monotonicNs(void) {
    return yudi_asg_mach_ticks_to_ns(mach_continuous_time(), gTimebase.numer, gTimebase.denom);
}

static bool consoleIsUid0(void) {
    uid_t uid = 0;
    CFStringRef user = SCDynamicStoreCopyConsoleUser(NULL, &uid, NULL);
    if (!user) return true;
    char name[128] = "";
    const bool got = CFStringGetCString(user, name, sizeof(name), kCFStringEncodingUTF8);
    CFRelease(user);
    return yudi_asg_is_console_loginwindow(got, (uint32_t)uid, name);
}

static bool inspectAudiomxd(int32_t *outPid, bool *outStopped, uint64_t *outCpuNs, bool *outCpuValid) {
    *outPid = -1;
    *outStopped = false;
    *outCpuNs = 0;
    *outCpuValid = false;

    pid_t pids[4096];
    const int bytes = proc_listallpids(pids, (int)sizeof(pids));
    const int count = bytes > 0 ? (int)((size_t)bytes / sizeof(pid_t)) : 0;
    for (int i = 0; i < count; ++i) {
        if (pids[i] <= 1) continue;
        struct proc_bsdinfo bi;
        if (proc_pidinfo(pids[i], PROC_PIDTBSDINFO, 0, &bi, (int)sizeof(bi)) != (int)sizeof(bi)) continue;
        if (strcmp(bi.pbi_comm, "audiomxd") != 0) continue;
        char path[PROC_PIDPATHINFO_MAXSIZE] = "";
        if (proc_pidpath(pids[i], path, sizeof(path)) <= 0) continue;
        if (!yudi_asg_is_expected_audiomxd(bi.pbi_comm, path)) continue;

        *outPid = (int32_t)pids[i];
        *outStopped = (bi.pbi_status == SSTOP);
        struct rusage_info_v4 ru;
        memset(&ru, 0, sizeof(ru));
        if (proc_pid_rusage(pids[i], RUSAGE_INFO_V4, (rusage_info_t *)&ru) == 0) {
            *outCpuNs = yudi_asg_mach_ticks_to_ns(ru.ri_user_time + ru.ri_system_time,
                                                  gTimebase.numer, gTimebase.denom);
            *outCpuValid = true;
        }
        return true;
    }
    return false;
}

static void applyAudioAction(const yudi_asg_decision_t *dec) {
    if (dec->action == YUDI_ASG_NONE || dec->action_pid <= 1) return;
    if (gDryRun) {
        char msg[96];
        snprintf(msg, sizeof(msg), "dry-run %s audiomxd(%d) cpu=%u.%u%%",
                 dec->action == YUDI_ASG_STOP_TARGET ? "SIGSTOP" : "SIGCONT",
                 dec->action_pid, dec->cpu_permille / 10u, dec->cpu_permille % 10u);
        say("audio-guard", msg);
        return;
    }
    const int sig = (dec->action == YUDI_ASG_STOP_TARGET) ? SIGSTOP : SIGCONT;
    if (kill((pid_t)dec->action_pid, sig) != 0) {
        if (dec->action == YUDI_ASG_STOP_TARGET) {
            yudi_asg_on_stop_failed(&gAudioState);
        }
        return;
    }
    char msg[96];
    snprintf(msg, sizeof(msg), "%s audiomxd(%d) cpu=%u.%u%%",
             sig == SIGSTOP ? "paused" : "resumed",
             dec->action_pid, dec->cpu_permille / 10u, dec->cpu_permille % 10u);
    say("audio-guard", msg);
}

static void releaseAudioForSleepOrExit(bool waitAfterResume) {
    int32_t pid = -1;
    bool stopped = false, valid = false;
    uint64_t cpuNs = 0;
    (void)inspectAudiomxd(&pid, &stopped, &cpuNs, &valid);
    pthread_mutex_lock(&gAudioMu);
    const yudi_asg_decision_t dec = yudi_asg_release(&gAudioState, pid, stopped);
    if (dec.action == YUDI_ASG_RESUME_TARGET && dec.action_pid > 1 && !gDryRun) {
        (void)kill((pid_t)dec.action_pid, SIGCONT);
        say("audio-guard", "resumed audiomxd before sleep/exit");
    }
    pthread_mutex_unlock(&gAudioMu);
    if (waitAfterResume && dec.action == YUDI_ASG_RESUME_TARGET && !gDryRun) {
        usleep(1200000);
    }
}

static void *audioGuardThread(void *arg) {
    (void)arg;
    int32_t pid = -1;
    bool stopped = false, valid = false;
    uint64_t cpuNs = 0;
    (void)inspectAudiomxd(&pid, &stopped, &cpuNs, &valid);
    pthread_mutex_lock(&gAudioMu);
    yudi_asg_decision_t initDec = yudi_asg_on_startup(&gAudioState, pid, stopped);
    applyAudioAction(&initDec);
    pthread_mutex_unlock(&gAudioMu);

    bool prevUid0 = consoleIsUid0();
    while (!gStop) {
        const bool uid0 = consoleIsUid0();
        if (uid0 != prevUid0) {
            prevUid0 = uid0;
            (void)inspectAudiomxd(&pid, &stopped, &cpuNs, &valid);
            pthread_mutex_lock(&gAudioMu);
            yudi_asg_decision_t cdec = yudi_asg_on_console_changed(&gAudioState, uid0, pid, stopped);
            applyAudioAction(&cdec);
            pthread_mutex_unlock(&gAudioMu);
        }

        pthread_mutex_lock(&gAudioMu);
        const bool shouldPoll = yudi_asg_should_poll(&gAudioState, uid0);
        const bool paused = gAudioState.paused_by_guard;
        const int32_t pausedPid = gAudioState.paused_pid;
        const uint32_t breathMs = gAudioState.cfg.breath_ms;
        pthread_mutex_unlock(&gAudioMu);

        if (!shouldPoll) {
            usleep(1000000);
            continue;
        }

        if (paused && pausedPid > 1 && uid0) {
            /* Breath window: resume briefly so XPC queries answer without deadlocking. */
            if (!gDryRun) (void)kill((pid_t)pausedPid, SIGCONT);
            const uint64_t bStart = monotonicNs();
            uint64_t startCpu = 0;
            (void)inspectAudiomxd(&pid, &stopped, &startCpu, &valid);
            usleep(breathMs * 1000u);
            if (gStop) break;
            const uint64_t bEnd = monotonicNs();
            uint64_t endCpu = 0;
            (void)inspectAudiomxd(&pid, &stopped, &endCpu, &valid);
            pthread_mutex_lock(&gAudioMu);
            if (!consoleIsUid0()) {
                yudi_asg_decision_t rdec = yudi_asg_release(&gAudioState, pid, stopped);
                applyAudioAction(&rdec);
            } else if (valid) {
                yudi_asg_decision_t bdec = yudi_asg_on_breath_end(&gAudioState, pid, bStart, startCpu, bEnd, endCpu);
                applyAudioAction(&bdec);
            }
            pthread_mutex_unlock(&gAudioMu);
            usleep(950000);
            continue;
        }

        (void)inspectAudiomxd(&pid, &stopped, &cpuNs, &valid);
        yudi_asg_sample_t sample;
        sample.now_ns = monotonicNs();
        sample.console_is_uid0 = uid0;
        sample.target_pid = pid;
        sample.target_cpu_time_ns = cpuNs;
        sample.target_cpu_time_valid = valid;
        sample.target_is_stopped = stopped;
        pthread_mutex_lock(&gAudioMu);
        yudi_asg_decision_t dec = yudi_asg_evaluate_sample(&gAudioState, &sample);
        applyAudioAction(&dec);
        pthread_mutex_unlock(&gAudioMu);
        usleep(1000000);
    }
    return NULL;
}

static void ensureTcpBufferFloor(const char *name, uint32_t minBytes) {
    uint32_t cur = 0;
    size_t sz = sizeof(cur);
    if (sysctlbyname(name, &cur, &sz, NULL, 0) != 0 || sz != sizeof(cur)) {
        return;
    }
    if (cur < minBytes) {
        (void)sysctlbyname(name, NULL, NULL, &minBytes, sizeof(minBytes));
    }
}

static int screenWait(uint32_t seen, uint32_t ms, uint32_t *now) {
    uint32_t ask[2] = {seen, ms};
    size_t len = sizeof(*now);
    return sysctlbyname("kern.yudi.screen_wait", now, &len, ask, sizeof(ask));
}

static int kernelReady(void) {
    char text[256] = "";
    size_t len = sizeof(text) - 1;
    return sysctlbyname("kern.yudi.sleep_status", text, &len, NULL, 0) == 0 &&
           strncmp(text, "stage=2 ", 8) == 0;
}

static int onBattery(void) {
    CFTypeRef info = IOPSCopyPowerSourcesInfo();
    if (!info) return 0;
    CFStringRef type = IOPSGetProvidingPowerSourceType(info);
    const int battery = type && CFEqual(type, CFSTR(kIOPMBatteryPowerKey));
    CFRelease(info);
    return battery;
}

static int busy(char *who, size_t size) {
    CFDictionaryRef all = NULL;
    if (IOPMCopyAssertionsByProcess(&all) != kIOReturnSuccess) {
        strlcpy(who, "no answer from powerd", size);
        return 1;
    }
    if (!all) return 0;
    int found = 0;
    const CFIndex n = CFDictionaryGetCount(all);
    const void **pids = calloc((size_t)n + 1, sizeof(*pids));
    const void **lists = calloc((size_t)n + 1, sizeof(*lists));
    if (pids && lists) CFDictionaryGetKeysAndValues(all, pids, lists);
    for (CFIndex i = 0; pids && lists && i < n && !found; ++i) {
        int pid = 0;
        CFNumberGetValue(pids[i], kCFNumberIntType, &pid);
        for (CFIndex k = 0; k < CFArrayGetCount(lists[i]) && !found; ++k) {
            CFDictionaryRef a = CFArrayGetValueAtIndex(lists[i], k);
            CFStringRef type = CFDictionaryGetValue(a, kIOPMAssertionTypeKey);
            CFStringRef name = CFDictionaryGetValue(a, kIOPMAssertionNameKey);
            CFNumberRef level = CFDictionaryGetValue(a, kIOPMAssertionLevelKey);
            int on = 0;
            if (level) CFNumberGetValue(level, kCFNumberIntType, &on);
            if (!type || !on) continue;
            if (!CFEqual(type, CFSTR("PreventUserIdleSystemSleep")) &&
                !CFEqual(type, CFSTR("NoIdleSleepAssertion")) &&
                !CFEqual(type, CFSTR("PreventSystemSleep"))) continue;
            char proc[64] = "?";
            char text[128] = "";
            proc_name(pid, proc, sizeof(proc));
            if (name) CFStringGetCString(name, text, sizeof(text), kCFStringEncodingUTF8);
            if (strcmp(proc, "powerd") == 0 && strstr(text, "display is on")) continue;
            snprintf(who, size, "%s (%d) %s", proc, pid, text);
            found = 1;
        }
    }
    free(pids);
    free(lists);
    CFRelease(all);
    return found;
}

static int usbDevice(void) {
    io_iterator_t it = IO_OBJECT_NULL;
    if (IOServiceGetMatchingServices(kIOMainPortDefault, IOServiceMatching("IOUSBHostDevice"), &it) != kIOReturnSuccess) {
        return 0;
    }
    const io_object_t one = IOIteratorNext(it);
    if (one) IOObjectRelease(one);
    IOObjectRelease(it);
    return one != IO_OBJECT_NULL;
}

int main(int argc, char **argv) {
    uint32_t grace = 10, again = 30, state = 0;
    int ac = 0, noAudioGuard = 0, c;
    while ((c = getopt(argc, argv, "g:r:anA")) != -1) {
        if (c == 'g') grace = (uint32_t)atoi(optarg);
        else if (c == 'r') again = (uint32_t)atoi(optarg);
        else if (c == 'a') ac = 1;
        else if (c == 'n') gDryRun = 1;
        else if (c == 'A') noAudioGuard = 1;
        else return 2;
    }
    if (grace < 3 || grace > 3600) grace = 10;
    if (again < 5 || again > 3600) again = 30;

    mach_timebase_info(&gTimebase);
    yudi_asg_init(&gAudioState, NULL);

    struct sigaction sa;
    memset(&sa, 0, sizeof(sa));
    sa.sa_handler = onSignal;
    sigaction(SIGTERM, &sa, NULL);
    sigaction(SIGINT, &sa, NULL);

    pthread_t audioTh = 0;
    bool audioStarted = false;
    if (!noAudioGuard) {
        if (pthread_create(&audioTh, NULL, audioGuardThread, NULL) == 0) {
            audioStarted = true;
        }
    }

    if (!gDryRun) {
        ensureTcpBufferFloor("net.inet.tcp.sendspace", 2097152u);
        ensureTcpBufferFloor("net.inet.tcp.recvspace", 524288u);
    }

    const bool hasScreenWait = (screenWait(~0u, 1, &state) == 0);
    if (!hasScreenWait) {
        say("started", "kern.yudi.screen_wait unavailable; running audio-guard only");
        while (!gStop) sleep(5);
        if (audioStarted) pthread_join(audioTh, NULL);
        releaseAudioForSleepOrExit(false);
        return 0;
    }

    io_connect_t pm = IOPMFindPowerManagement(MACH_PORT_NULL);
    if (!pm) {
        fprintf(stderr, "no power management\n");
        gStop = 1;
        if (audioStarted) pthread_join(audioTh, NULL);
        releaseAudioForSleepOrExit(false);
        return 1;
    }

    say("started", gDryRun ? "dry run (sleep + audio-guard)" : "active (sleep + audio-guard)");
    while (!gStop) {
        const uint32_t was = state;
        if (!(state & 1u)) {
            if (screenWait(was, 0, &state) != 0 && errno != EINTR) {
                if (gStop) break;
                perror("screen_wait");
                break;
            }
            continue;
        }
        for (uint32_t wait = grace; !gStop && state == was;) {
            if (screenWait(was, wait * 1000u, &state) != 0 && errno != EINTR) {
                if (gStop) break;
                perror("screen_wait");
                goto done;
            }
            if (gStop || state != was) break;
            char who[224];
            wait = again;
            if (!kernelReady()) {
                say("stays awake", "platform-sleep not armed (kern.yudi.sleep_status != stage=2)");
                continue;
            }
            if (!ac && !onBattery()) { say("stays awake", "external power"); continue; }
            if (busy(who, sizeof(who))) { say("stays awake", who); continue; }
            if (usbDevice()) { say("stays awake", "USB device connected"); continue; }
            if (gDryRun) { say("would sleep", ""); continue; }
            releaseAudioForSleepOrExit(true);
            if (screenWait(was, 1, &state) == 0 && state != was) break;
            say("sleep", "entering s2idle via IOPMSleepSystem");
            const IOReturn rc = IOPMSleepSystem(pm);
            if (rc != kIOReturnSuccess) {
                snprintf(who, sizeof(who), "0x%x", rc);
                say("refused", who);
                continue;
            }
            sleep(5);
            say("awake again", "");
            wait = grace;
        }
    }

done:
    gStop = 1;
    if (audioStarted) pthread_join(audioTh, NULL);
    releaseAudioForSleepOrExit(false);
    return 0;
}
