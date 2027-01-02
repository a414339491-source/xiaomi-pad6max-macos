// SPDX-License-Identifier: BSD-2-Clause-Patent
// Pure-kernel Virtual UVC 1.1 Camera Host Controller for yudi (SM8475).
//
// Subclasses stock AppleUSBHostController & AppleUSBHostPort (macOS 27.3 IOUSBHostFamily)
// to present yudi S5KJN1 (Rear) and IMX596 (Front) cameras as standard USB 2.0 High-Speed
// UVC 1.1 Bulk-IN cameras (1280x720 YUY2 @ 30fps). Matched automatically by macOS's built-in
// pre-signed UVCAssistant.systemextension with zero userspace components or signing required.
// Frames are delivered only after a successful hardware grab; a failed grab completes
// the Bulk-IN request with an error instead of a synthetic image.
#include <IOKit/IOLib.h>
#include <IOKit/IOLocks.h>
#include <IOKit/IOWorkLoop.h>
#include <IOKit/IOPlatformExpert.h>
#include <IOKit/IOMemoryDescriptor.h>
#include <IOKit/pwr_mgt/IOPM.h>
#include <libkern/OSKextLib.h>
#include <libkern/c++/OSData.h>
#include <libkern/c++/OSDictionary.h>
#include <libkern/c++/OSNumber.h>
#include <libkern/c++/OSString.h>
#include <kern/thread.h>
#include <kern/clock.h>
#include <pexpert/pexpert.h>
#include <string.h>
#include "OriginalUsbUvcABI.h"
#include "ShengUvcProto.h"
#include "QcomCameraDarwin.h"
#include "YudiCamTopology.h"

extern kmod_info_t g_kernel_kmod_info;

namespace {

using sheng_uvc::kCamRear;
using sheng_uvc::kCamFront;
using sheng_uvc::kCamCount;
using sheng_uvc::kFrameBytes;
using sheng_uvc::kFrameWidth;
using sheng_uvc::kFrameHeight;
using sheng_uvc::kHeaderBytes;
using sheng_uvc::UsbSetupPacket;
using sheng_uvc::UvcProbeCommit;

constexpr uint32_t kUsbSpeedHigh = 2u; // High-Speed (480 Mbps)
constexpr uint64_t kRetryBackoffNs = 5000000000ULL; // 5 s retry throttle on HW start failure
constexpr uint32_t kMaxStartRetries = 3u;           // cap failed HW starts per continuous stream session
constexpr uint32_t kIdleCloseMs = 500u;             // 500 ms idle Bulk-IN closes sensor HW
constexpr uint32_t kFirstFrameWaitMs = 400u;        // warmup wait for first hardware frame
constexpr uint32_t kFrameWaitMs = 100u;
constexpr uint64_t kFastFailThreshNs = 15000000ULL; // 15 ms threshold for non-blocking grab failure backoff
constexpr uint32_t kWakePollMs  = 500u;

struct CreatePipeArgs {
    const void *endpointDescriptor;
    const void *configurationDescriptor;
    IOService  *device;
    IOService  *interface;
};

static uint64_t nowNanoseconds()
{
    uint64_t ns = 0;
    absolutetime_to_nanoseconds(mach_absolute_time(), &ns);
    return ns;
}

static uint64_t nowMicroframes()
{
    return nowNanoseconds() / 125000ULL;
}

struct QueuedReq {
    void     *req = nullptr;
    void     *pipe = nullptr;
    uint32_t  camIdx = 0;
    bool      isBulk = false;
};

constexpr size_t kMaxQueue = 64;

struct UvcStats {
    uint32_t stage = 0;
    uint32_t portsCreated = 0;
    uint32_t devicesCreated = 0;
    uint32_t pipesCreated = 0;
    uint32_t ctrlReqs = 0;
    uint32_t ctrlDone = 0;
    uint32_t uvcProbeReqs = 0;
    uint32_t uvcCommitReqs = 0;
    uint32_t bulkReqs = 0;
    uint32_t bulkFramesSent = 0;
    uint32_t bulkUnderruns = 0;
    uint32_t bulkAborts = 0;
    uint32_t streamOpens = 0;
    uint32_t streamCloses = 0;
    IOReturn hcPwrRc = 0;
    IOReturn p0PwrRc = 0;
    IOReturn p0ResetRc = 0;
    IOReturn p1ResetRc = 0;
    IOReturn d0PwrRc = 0;
    IOReturn d1PwrRc = 0;
};

static UvcStats gUvcStats;
static uint32_t gUvcStarted;

static bool camIsProbed(uint32_t camIdx)
{
    QcomCameraInfo info{};
    qcom_camera_get_info(&info);
    if (camIdx == kCamRear) {
        return info.rear_probed != 0u &&
               yudi_cam_sensor_id_ok(info.rear_chip_id, YUDI_CAM_REAR_CHIP_ID) == 0;
    }
    if (camIdx == kCamFront) {
        return info.front_probed != 0u &&
               yudi_cam_sensor_id_ok(info.front_chip_id, YUDI_CAM_FRONT_CHIP_ID) == 0;
    }
    return false;
}

} // namespace

// ============================================================================
// ShengVirtualUvcPort : AppleUSBHostPort
// ============================================================================
class ShengVirtualUvcPort : public AppleUSBHostPort {
    OSDeclareDefaultStructors(ShengVirtualUvcPort)
public:
    uint32_t   camIdx = 0;
    bool       builtIn = false;
    bool       powered = true;
    IOService *createdDev = nullptr;

    bool start(IOService *provider) override {
        if (!AppleUSBHostPort::start(provider)) return false;
        this->setProperty("UsbConnector", sheng_uvc::uvcPortConnector(camIdx, builtIn), 32);
        return true;
    }

    IOReturn PORT_POWER_OFF() override {
        powered = false;
        return kIOReturnSuccess;
    }
    IOReturn PORT_POWER_ON() override {
        powered = true;
        return kIOReturnSuccess;
    }
    IOReturn PORT_SUSPEND() override {
        return kIOReturnSuccess;
    }
    IOReturn PORT_RESUME() override {
        return kIOReturnSuccess;
    }
    IOService *PORT_RESET_AND_CREATE_DEVICE(uint32_t options) override {
        IOService *dev = this->PORT_CREATE_DEVICE(options);
        if (dev) createdDev = dev;
        return dev;
    }
    IOReturn PORT_GET_STATUS_GATED(uint32_t &status) override {
        status |= this->PORT_GET_PORT_TYPE();
        if (powered) {
            status |= 0x0300u | 0x1000u; // Connected High-Speed + Enabled
        }
        return kIOReturnSuccess;
    }
    uint32_t PORT_GET_SPEED() override {
        return powered ? kUsbSpeedHigh : 8u /* None */;
    }
};

OSDefineMetaClassAndStructors(ShengVirtualUvcPort, AppleUSBHostPort)

// ============================================================================
// ShengVirtualUvcController : AppleUSBHostController
// ============================================================================
class ShengVirtualUvcController : public AppleUSBHostController {
    OSDeclareDefaultStructors(ShengVirtualUvcController)
    using super = AppleUSBHostController;
public:
    IOLock              *qLock = nullptr;
    QueuedReq            queue[kMaxQueue]{};
    size_t               qCount = 0;
    void                *ctrlDoneQ[kMaxQueue]{};
    size_t               ctrlDoneCnt = 0;
    bool                 ctrlThreadRunning = false;
    bool                 ctrlThreadStop = false;
    UvcProbeCommit       probeState[kCamCount]{};
    UvcProbeCommit       commitState[kCamCount]{};
    uint8_t              cfgVal[kCamCount]{};
    IOService           *devByCam[kCamCount]{};
    ShengVirtualUvcPort *ports[kCamCount]{};
    uint32_t             portCamMap[kCamCount + 1]{}; // portNum (1..2) -> camIdx
    uint32_t             numPorts = 0;
    uint16_t             nextUsbAddr = 0;
    bool                 frontBuiltIn = true;
    bool                 builtInByCam[kCamCount]{};
    bool                 portsCreatedFlag = false;
    bool                 streamerRunning = false;
    bool                 streamerStop = false;
    uint8_t             *yuy2Buf = nullptr;

    bool init(OSDictionary *dict = nullptr) override {
        if (!super::init(dict)) return false;
        qLock = IOLockAlloc();
        for (uint32_t i = 0; i < kCamCount; ++i) {
            probeState[i] = sheng_uvc::defaultProbeCommit();
            commitState[i] = sheng_uvc::defaultProbeCommit();
        }
        return qLock != nullptr;
    }

    bool start(IOService *provider) override {
        if (!super::start(provider)) return false;
        int builtinArg = 1;
        PE_parse_boot_argn("cam-builtin", &builtinArg, sizeof(builtinArg));
        frontBuiltIn = (builtinArg != 0);
        if (!ctrlThreadRunning) {
            ctrlThreadRunning = true;
            ctrlThreadStop = false;
            thread_t thr = nullptr;
            if (kernel_thread_start(ctrlCompleterEntry, this, &thr) == KERN_SUCCESS) {
                thread_deallocate(thr);
            } else {
                ctrlThreadRunning = false;
            }
        }
        if (!portsCreatedFlag) {
            if (this->HC_CREATE_PORTS() != kIOReturnSuccess) return false;
        }
        return true;
    }

    void free() override {
        if (qLock) {
            IOLockLock(qLock);
            streamerStop = true;
            ctrlThreadStop = true;
            IOLockWakeup(qLock, &ctrlDoneCnt, false);
            IOLockWakeup(qLock, &qCount, false);
            IOLockUnlock(qLock);
        }
        if (yuy2Buf) { IOFreeData(yuy2Buf, kFrameBytes); yuy2Buf = nullptr; }
        if (qLock) { IOLockFree(qLock); qLock = nullptr; }
        super::free();
    }

    static constexpr size_t kBulkBatchMax = 8;

    static IOReturn completeReqAction(OSObject *, void *arg0, void *, void *, void *) {
        if (arg0) uvc_req_complete(arg0);
        return kIOReturnSuccess;
    }

    static IOReturn completeBatchAction(OSObject *, void *arg0, void *arg1, void *, void *) {
        void **reqs = static_cast<void **>(arg0);
        const size_t n = reinterpret_cast<size_t>(arg1);
        for (size_t i = 0; i < n; ++i) {
            if (reqs[i]) uvc_req_complete(reqs[i]);
        }
        return kIOReturnSuccess;
    }

    void completeReqOnWorkLoop(void *req) {
        if (!req) return;
        IOService *dev = uvc_req_get_device(req);
        IOWorkLoop *wl = dev ? dev->getWorkLoop() : this->getWorkLoop();
        if (wl) {
            (void)wl->runAction(completeReqAction, this, req);
        } else {
            uvc_req_complete(req);
        }
    }

    void completeReqBatchOnWorkLoop(void **reqs, size_t count) {
        if (!reqs || count == 0) return;
        if (count == 1) { completeReqOnWorkLoop(reqs[0]); return; }
        IOService *dev = uvc_req_get_device(reqs[0]);
        IOWorkLoop *wl = dev ? dev->getWorkLoop() : this->getWorkLoop();
        if (wl) {
            (void)wl->runAction(completeBatchAction, this, reqs, reinterpret_cast<void *>(count));
        } else {
            for (size_t i = 0; i < count; ++i) uvc_req_complete(reqs[i]);
        }
    }

    void enqueueCtrlDoneLocked(void *req) {
        if (ctrlDoneCnt < kMaxQueue) {
            ctrlDoneQ[ctrlDoneCnt++] = req;
            IOLockWakeup(qLock, &ctrlDoneCnt, true);
        }
    }

    static void ctrlCompleterEntry(void *arg, wait_result_t) {
        static_cast<ShengVirtualUvcController *>(arg)->ctrlCompleterLoop();
        thread_terminate(current_thread());
    }

    void ctrlCompleterLoop() {
        for (;;) {
            void *req = nullptr;
            IOLockLock(qLock);
            while (ctrlDoneCnt == 0 && !ctrlThreadStop) {
                AbsoluteTime dl{};
                clock_interval_to_deadline(kWakePollMs, kMillisecondScale, &dl);
                (void)IOLockSleepDeadline(qLock, &ctrlDoneCnt, dl, THREAD_UNINT);
            }
            if (ctrlThreadStop && ctrlDoneCnt == 0) {
                ctrlThreadRunning = false;
                IOLockUnlock(qLock);
                break;
            }
            req = ctrlDoneQ[0];
            for (size_t i = 1; i < ctrlDoneCnt; ++i) ctrlDoneQ[i - 1] = ctrlDoneQ[i];
            --ctrlDoneCnt;
            IOLockUnlock(qLock);

            completeReqOnWorkLoop(req);
            gUvcStats.ctrlDone++;
        }
    }

    IOReturn HC_CREATE_PORTS() override {
        if (portsCreatedFlag) return kIOReturnSuccess;
        portsCreatedFlag = true;
        IOReturn rc = super::HC_CREATE_PORTS();
        if (rc != kIOReturnSuccess) return rc;

        // Enumerate Rear FIRST (Port 1, PID 0x8551) and Front SECOND (Port 2, PID 0x8550) so Front
        // is the most-recently-attached device (matching first in IOKit LIFO discovery and becoming
        // macOS's default systemPreferredCamera on a tablet).
        uint32_t camsToExpose[kCamCount]{};
        uint32_t nCams = 0;
        // Expose Front camera first on Port 1 so Photo Booth, FaceTime, and video apps default to Front.
        if (camIsProbed(kCamFront)) camsToExpose[nCams++] = kCamFront;
        if (camIsProbed(kCamRear))  camsToExpose[nCams++] = kCamRear;
        if (nCams > numPorts) nCams = numPorts;

        for (uint32_t i = 0; i < nCams; ++i) {
            const uint32_t portNum = i + 1u;
            const uint32_t camIdx = camsToExpose[i];
            const bool isBuiltIn = (camIdx == kCamFront) && frontBuiltIn;
            portCamMap[portNum] = camIdx;
            builtInByCam[camIdx] = isBuiltIn;

            OSDictionary *pdict = OSDictionary::withCapacity(6);
            if (!pdict) continue;
            OSData *pnData = OSData::withBytes(&portNum, sizeof(portNum));
            OSData *pData  = OSData::withBytes(&portNum, sizeof(portNum));
            OSNumber *conn = OSNumber::withNumber(
                static_cast<unsigned long long>(sheng_uvc::uvcPortConnector(camIdx, frontBuiltIn)), 32);
            const uint32_t locId = 0x05100000u + (portNum << 16);
            OSNumber *loc  = OSNumber::withNumber(locId, 32);
            if (pnData) { pdict->setObject("usb-port-number", pnData); pnData->release(); }
            if (pData)  { pdict->setObject("port", pData); pData->release(); }
            if (conn)   { pdict->setObject("UsbConnector", conn); conn->release(); }
            if (loc)    { pdict->setObject("locationID", loc); loc->release(); }

            auto *port = new ShengVirtualUvcPort;
            if (port && port->init(pdict)) {
                port->camIdx = camIdx;
                port->builtIn = isBuiltIn;
                port->powered = true;
                if (port->attach(this)) {
                    if (port->start(this)) {
                        ports[i] = port;
                        port->registerService();
                        gUvcStats.portsCreated++;
                    } else {
                        port->detach(this);
                        port->release();
                    }
                } else {
                    port->release();
                }
            } else if (port) {
                port->release();
            }
            pdict->release();
        }
        return kIOReturnSuccess;
    }

    IOService *HC_CREATE_DEVICE(uint32_t speed, uint32_t routeOrPort, uint32_t options) override {
        uint16_t addr = ++nextUsbAddr;
        if (addr == 0 || addr > 127u) addr = nextUsbAddr = 1u;
        IOService *dev = this->HC_CREATE_IOUSB_DEVICE(speed ? speed : kUsbSpeedHigh, addr, options);
        if (dev) {
            uint32_t portNum = routeOrPort;
            if (portNum > kCamCount) portNum = (routeOrPort >> 20) & 0xfu;
            const uint32_t camIdx = (portNum >= 1u && portNum <= kCamCount) ? portCamMap[portNum] : portCamMap[1];
            if (camIdx < kCamCount) {
                devByCam[camIdx] = dev;
                dev->setProperty("Built-In", builtInByCam[camIdx]);
            }
            gUvcStats.devicesCreated++;
        }
        return dev;
    }

    IOReturn HC_DESTROY_DEVICE(IOService *dev) override {
        for (uint32_t i = 0; i < kCamCount; ++i) {
            if (devByCam[i] == dev) {
                devByCam[i] = nullptr;
                qcom_camera_stop(i);
            }
        }
        return kIOReturnSuccess;
    }

    IOReturn HC_CREATE_PIPE_GATED(void *argsRaw, void **outPipe) override {
        if (!argsRaw || !outPipe) return kIOReturnBadArgument;
        const auto *a = static_cast<const CreatePipeArgs *>(argsRaw);
        const uint16_t addr = a->device ? uvc_dev_get_address(a->device) : 0u;
        void *pipe = uvc_pipe_create(a->endpointDescriptor, a->configurationDescriptor,
                                     this, a->device, a->interface, static_cast<uint8_t>(kUsbSpeedHigh), addr);
        *outPipe = pipe;
        if (!pipe) return kIOReturnNoMemory;
        gUvcStats.pipesCreated++;
        return kIOReturnSuccess;
    }

    uint32_t camForDevice(IOService *dev) const {
        if (dev) {
            for (uint32_t i = 0; i < kCamCount; ++i) {
                if (ports[i] && (ports[i]->createdDev == dev || dev->getProvider() == ports[i]))
                    return ports[i]->camIdx;
            }
            for (uint32_t i = 0; i < kCamCount; ++i)
                if (devByCam[i] == dev) return i;
            const uint16_t addr = uvc_dev_get_address(dev);
            if (addr >= 1 && addr <= kCamCount) return portCamMap[addr];
        }
        return portCamMap[1];
    }

    IOReturn handleControl(void *req, uint32_t camIdx, const UsbSetupPacket *s) {
        gUvcStats.ctrlReqs++;
        IOMemoryDescriptor *buf = uvc_req_get_buffer(req);
        const uint32_t ioLen = uvc_req_get_io_length(req);
        const bool isIn = (s->bmRequestType & 0x80u) != 0;
        const uint8_t reqType = (s->bmRequestType >> 5) & 0x03u; // 0=Std, 1=Class
        const uint8_t recip   = s->bmRequestType & 0x1fu;

        uint8_t resp[256]{};
        uint32_t respLen = 0;
        IOReturn status = kIOReturnSuccess;

        if (reqType == 0) {
            switch (s->bRequest) {
            case 0x06: { // GET_DESCRIPTOR
                const uint8_t dType = static_cast<uint8_t>(s->wValue >> 8);
                const uint8_t dIdx  = static_cast<uint8_t>(s->wValue & 0xffu);
                if (dType == 0x01) {
                    respLen = sheng_uvc::buildDeviceDesc(camIdx, resp);
                } else if (dType == 0x02) {
                    memcpy(resp, sheng_uvc::kConfigDesc, sizeof(sheng_uvc::kConfigDesc));
                    respLen = sizeof(sheng_uvc::kConfigDesc);
                } else if (dType == 0x06) {
                    memcpy(resp, sheng_uvc::kDeviceQualDesc, sizeof(sheng_uvc::kDeviceQualDesc));
                    respLen = sizeof(sheng_uvc::kDeviceQualDesc);
                } else if (dType == 0x03) {
                    respLen = sheng_uvc::buildStringDesc(dIdx, camIdx, resp, sizeof(resp),
                                                         camIdx < kCamCount ? builtInByCam[camIdx] : false);
                    if (!respLen) status = kIOReturnNotResponding;
                } else {
                    status = kIOReturnUnsupported;
                }
                break;
            }
            case 0x05: // SET_ADDRESS
                break;
            case 0x09: // SET_CONFIGURATION
                cfgVal[camIdx] = static_cast<uint8_t>(s->wValue & 0xffu);
                break;
            case 0x08: // GET_CONFIGURATION
                resp[0] = cfgVal[camIdx];
                respLen = 1;
                break;
            case 0x0B: // SET_INTERFACE
                break;
            case 0x0A: // GET_INTERFACE
                resp[0] = 0;
                respLen = 1;
                break;
            case 0x00: // GET_STATUS
                resp[0] = 0; resp[1] = 0;
                respLen = 2;
                break;
            case 0x01: // CLEAR_FEATURE
            case 0x03: // SET_FEATURE
                break;
            default:
                status = kIOReturnUnsupported;
                break;
            }
        } else if (reqType == 1 && recip == 1) {
            const uint8_t iface = static_cast<uint8_t>(s->wIndex & 0xffu);
            const uint8_t cs    = static_cast<uint8_t>(s->wValue >> 8);
            const uint8_t bReq  = s->bRequest;

            if (iface == 1 && (cs == 0x01 || cs == 0x02)) {
                UvcProbeCommit &st = (cs == 0x01) ? probeState[camIdx] : commitState[camIdx];
                if (cs == 0x01) gUvcStats.uvcProbeReqs++;
                else            gUvcStats.uvcCommitReqs++;

                if (bReq == 0x01 && !isIn) {
                    UvcProbeCommit incoming = sheng_uvc::defaultProbeCommit();
                    if (buf && ioLen >= 26u) {
                        const uint32_t n = ioLen < sizeof(UvcProbeCommit)
                                               ? ioLen
                                               : static_cast<uint32_t>(sizeof(UvcProbeCommit));
                        buf->readBytes(0, &incoming, n);
                    }
                    st = sheng_uvc::defaultProbeCommit();
                    st.bmHint = incoming.bmHint;
                    if (cs == 0x02) probeState[camIdx] = st;
                    respLen = ioLen;
                } else if (isIn && (bReq == 0x81 || bReq == 0x82 || bReq == 0x83 || bReq == 0x87)) {
                    UvcProbeCommit out = (bReq == 0x81) ? st : sheng_uvc::defaultProbeCommit();
                    const uint32_t n = (ioLen >= 34u) ? 34u : ((ioLen >= 26u) ? 26u : ioLen);
                    memcpy(resp, &out, n);
                    respLen = n;
                } else if (isIn && bReq == 0x85) { // GET_LEN
                    resp[0] = 34; resp[1] = 0; respLen = 2;
                } else if (isIn && bReq == 0x86) { // GET_INFO
                    resp[0] = 0x03; respLen = 1;
                } else {
                    status = kIOReturnUnsupported;
                }
            } else if (iface == 0) {
                if (isIn && bReq == 0x81) {
                    resp[0] = 0; respLen = (ioLen > 0 && ioLen <= 4u) ? ioLen : 1u;
                } else if (isIn && bReq == 0x86) {
                    resp[0] = 0x01; respLen = 1;
                } else if (!isIn && bReq == 0x01) {
                    respLen = ioLen;
                } else {
                    status = kIOReturnUnsupported;
                }
            } else {
                status = kIOReturnUnsupported;
            }
        } else {
            status = kIOReturnUnsupported;
        }

        uint32_t xfer = 0;
        if (status == kIOReturnSuccess) {
            if (isIn) {
                xfer = respLen < ioLen ? respLen : ioLen;
                if (buf && xfer > 0) buf->writeBytes(0, resp, xfer);
            } else {
                xfer = ioLen;
            }
        }

        uvc_req_set_status(req, status);
        uvc_req_set_bytes_transferred(req, xfer);
        uvc_req_set_timestamp(req, mach_absolute_time());

        // Complete asynchronously after HC_IO_GATED returns so synchronous control callers never recurse on the gate.
        IOLockLock(qLock);
        if (ctrlDoneCnt < kMaxQueue) {
            enqueueCtrlDoneLocked(req);
            IOLockUnlock(qLock);
        } else {
            IOLockUnlock(qLock);
            uvc_req_complete(req);
            gUvcStats.ctrlDone++;
        }
        return kIOReturnSuccess;
    }

    IOReturn HC_IO_GATED(void *req) override {
        if (!req) return kIOReturnBadArgument;
        IOService *dev = uvc_req_get_device(req);
        const uint32_t camIdx = camForDevice(dev);
        void *pipe = uvc_req_get_pipe(req);
        const auto *ep = pipe ? static_cast<const uint8_t *>(uvc_pipe_get_ep_desc(pipe, 0)) : nullptr;
        const uint8_t epAddr = ep ? ep[2] : 0u;
        const uint8_t epAttr = ep ? (ep[3] & 0x03u) : 0u;

        if (!ep || (epAddr & 0x0fu) == 0u || epAttr == 0u) {
            const auto *setup = static_cast<const UsbSetupPacket *>(uvc_req_get_setup(req));
            if (setup) return handleControl(req, camIdx, setup);
        }

        const bool isBulk = (epAddr == 0x81u);

        IOLockLock(qLock);
        if (qCount >= kMaxQueue) {
            IOLockUnlock(qLock);
            uvc_req_set_status(req, kIOReturnNoResources);
            uvc_req_set_bytes_transferred(req, 0);
            uvc_req_complete(req);
            return kIOReturnSuccess;
        }
        queue[qCount++] = QueuedReq{req, pipe, camIdx, isBulk};
        if (isBulk) {
            gUvcStats.bulkReqs++;
            IOLockWakeup(qLock, &qCount, true);
        }
        bool needStartThread = isBulk && !streamerRunning;
        if (needStartThread) {
            streamerRunning = true;
            streamerStop = false;
        }
        IOLockUnlock(qLock);

        if (needStartThread) {
            thread_t thr = nullptr;
            if (kernel_thread_start(bulkStreamerEntry, this, &thr) == KERN_SUCCESS) {
                thread_deallocate(thr);
            } else {
                IOLockLock(qLock);
                streamerRunning = false;
                IOLockUnlock(qLock);
            }
        }
        return kIOReturnSuccess;
    }

    void abortPipeReqs(void *pipe, IOReturn status) {
        void *toAbort[kMaxQueue];
        size_t nAbort = 0;

        IOLockLock(qLock);
        size_t dst = 0;
        for (size_t i = 0; i < qCount; ++i) {
            if (!pipe || queue[i].pipe == pipe) {
                toAbort[nAbort++] = queue[i].req;
            } else {
                queue[dst++] = queue[i];
            }
        }
        qCount = dst;
        IOLockUnlock(qLock);

        for (size_t i = 0; i < nAbort; ++i) {
            gUvcStats.bulkAborts++;
            uvc_req_set_status(toAbort[i], status);
            uvc_req_set_bytes_transferred(toAbort[i], 0);
            IOService *dev = uvc_req_get_device(toAbort[i]);
            IOWorkLoop *wl = dev ? dev->getWorkLoop() : nullptr;
            if (wl && !wl->inGate()) {
                IOLockLock(qLock);
                if (ctrlDoneCnt < kMaxQueue) {
                    enqueueCtrlDoneLocked(toAbort[i]);
                    IOLockUnlock(qLock);
                    continue;
                }
                IOLockUnlock(qLock);
            }
            uvc_req_complete(toAbort[i]);
        }
    }

    IOReturn HC_ABORT_PIPE_GATED(void *pipe, IOReturn status, IOService *) override {
        abortPipeReqs(pipe, status ? status : kIOReturnAborted);
        return kIOReturnSuccess;
    }
    IOReturn HC_CLEAR_PIPE_STALL_GATED(void *) override { return kIOReturnSuccess; }
    IOReturn HC_SUSPEND_PIPES_GATED(void *) override { return kIOReturnSuccess; }
    IOReturn HC_RESUME_PIPES_GATED(void *) override { return kIOReturnSuccess; }
    IOReturn HC_ADJUST_PIPE_GATED(void *, void *) override { return kIOReturnSuccess; }
    IOReturn HC_CLOSE_PIPE_GATED(void *pipe) override {
        abortPipeReqs(pipe, kIOReturnAborted);
        return kIOReturnSuccess;
    }
    IOReturn HC_ENABLE_STREAMS_GATED(void *) override { return kIOReturnUnsupported; }
    IOReturn HC_DISABLE_STREAMS_GATED(void *) override { return kIOReturnUnsupported; }
    IOReturn HC_CREATE_STREAM_GATED(void *, void *, uint32_t, void **) override { return kIOReturnUnsupported; }
    IOReturn HC_ABORT_STREAM_GATED(void *, IOReturn) override { return kIOReturnUnsupported; }
    IOReturn HC_CLOSE_STREAM_GATED(void *) override { return kIOReturnUnsupported; }
    void *HC_GET_DMA_COMMAND(uint32_t, uint32_t) override { return nullptr; }
    bool HC_FILTER_OCCURRED(void *) override { return false; }
    void HC_INTERRUPT_OCCURRED(void *, int) override {}
    uint64_t HC_GET_RAW_MICROFRAME() override { return nowMicroframes(); }
    uint64_t HC_MAKE_MICROFRAME(uint64_t frame, uint64_t) const override { return frame; }
    IOReturn HC_GEN_REF_MICROFRAME(uint64_t &out) override {
        out = nowMicroframes();
        return kIOReturnSuccess;
    }

    size_t waitPopBulkBatch(QueuedReq *out, size_t maxCount) {
        IOLockLock(qLock);
        for (;;) {
            size_t popped = 0;
            size_t dst = 0;
            uint32_t batchCam = UINT32_MAX;
            for (size_t i = 0; i < qCount; ++i) {
                if (queue[i].isBulk && popped < maxCount &&
                    (batchCam == UINT32_MAX || queue[i].camIdx == batchCam)) {
                    batchCam = queue[i].camIdx;
                    out[popped++] = queue[i];
                } else {
                    queue[dst++] = queue[i];
                }
            }
            qCount = dst;
            if (popped > 0) {
                IOLockUnlock(qLock);
                return popped;
            }
            if (streamerStop) {
                IOLockUnlock(qLock);
                return 0;
            }
            AbsoluteTime dl{};
            clock_interval_to_deadline(kIdleCloseMs, kMillisecondScale, &dl);
            const int wr = IOLockSleepDeadline(qLock, &qCount, dl, THREAD_UNINT);
            if (wr == THREAD_TIMED_OUT) {
                bool hasBulk = false;
                for (size_t i = 0; i < qCount; ++i) {
                    if (queue[i].isBulk) { hasBulk = true; break; }
                }
                if (!hasBulk) {
                    IOLockUnlock(qLock);
                    return 0;
                }
            }
        }
    }

    static void bulkStreamerEntry(void *arg, wait_result_t) {
        static_cast<ShengVirtualUvcController *>(arg)->bulkStreamerLoop();
        thread_terminate(current_thread());
    }

    void bulkStreamerLoop() {
        if (!yuy2Buf) yuy2Buf = static_cast<uint8_t *>(IOMallocData(kFrameBytes));
        if (!yuy2Buf) {
            IOLockLock(qLock);
            streamerRunning = false;
            IOLockUnlock(qLock);
            return;
        }

        uint32_t openCam = UINT32_MAX;
        uint32_t failedCam = UINT32_MAX;
        uint32_t failCount = 0;
        uint64_t lastRetryNs = 0;
        uint32_t frameOff = kFrameBytes;
        uint32_t lastSeq = 0;
        uint32_t grabFailCount = 0;
        uint8_t  fid = 0;
        uint32_t framePts = 0;

        while (!streamerStop) {
            QueuedReq batch[kBulkBatchMax]{};
            const size_t nBatch = waitPopBulkBatch(batch, kBulkBatchMax);
            if (nBatch == 0) break;

            void *doneReqs[kBulkBatchMax]{};
            size_t nDone = 0;

            for (size_t b = 0; b < nBatch; ++b) {
                QueuedReq &qr = batch[b];
                if (openCam != qr.camIdx) {
                    const uint64_t nowNs = nowNanoseconds();
                    if (failedCam != qr.camIdx) failCount = 0;
                    if (failCount < kMaxStartRetries &&
                        (failedCam != qr.camIdx || (nowNs - lastRetryNs) >= kRetryBackoffNs)) {
                        if (openCam < kCamCount) {
                            qcom_camera_stop(openCam);
                            gUvcStats.streamCloses++;
                        }
                        if (qcom_camera_start(qr.camIdx) == 0) {
                            openCam = qr.camIdx;
                            failedCam = UINT32_MAX;
                            failCount = 0;
                            grabFailCount = 0;
                            gUvcStats.streamOpens++;
                        } else {
                            openCam = UINT32_MAX;
                            failedCam = qr.camIdx;
                            failCount++;
                            lastRetryNs = nowNs;
                        }
                        frameOff = kFrameBytes;
                        lastSeq = 0;
                    }
                }

                if (frameOff >= kFrameBytes) {
                    // Flush completed previous-frame chunks before blocking for the next hardware frame.
                    if (nDone > 0) {
                        completeReqBatchOnWorkLoop(doneReqs, nDone);
                        nDone = 0;
                    }
                    const uint64_t grabStartNs = nowNanoseconds();
                    int grabRc = -1;
                    if (openCam < kCamCount) {
                        const uint32_t waitMs = (lastSeq == 0u) ? kFirstFrameWaitMs : kFrameWaitMs;
                        grabRc = qcom_camera_grab_yuy2(openCam, yuy2Buf, kFrameWidth, kFrameHeight,
                                                       &lastSeq, waitMs);
                    }
                    const uint64_t grabElapsedNs = nowNanoseconds() - grabStartNs;
                    if (grabRc < 0) {
                        gUvcStats.bulkUnderruns++;
                        const uint32_t failIdx = grabFailCount++;
                        if (failIdx == 0u || (failIdx & 63u) == 0u) {
                            IOLog("[YUDI-CAM] grab failed req_cam=%u open_cam=%u rc=%d fails=%u; refusing synthetic frame\n",
                                  qr.camIdx, openCam, grabRc, failIdx + 1u);
                        }
                        if (openCam >= kCamCount || grabElapsedNs < kFastFailThreshNs) {
                            IOSleep(33u);
                        }
                        uvc_req_set_status(qr.req, kIOReturnUnderrun);
                        uvc_req_set_bytes_transferred(qr.req, 0);
                        uvc_req_set_timestamp(qr.req, mach_absolute_time());
                        doneReqs[nDone++] = qr.req;
                        continue;
                    }
                    grabFailCount = 0;
                    frameOff = 0;
                    fid ^= 1u;
                    framePts = static_cast<uint32_t>((nowNanoseconds() / 1000ULL) * 48ULL);
                }

                IOMemoryDescriptor *buf = uvc_req_get_buffer(qr.req);
                const uint32_t reqLen = uvc_req_get_io_length(qr.req);
                bool isEof = false;
                const uint32_t payload = sheng_uvc::computeChunkSize(frameOff, reqLen, &isEof);

                uint8_t hdr[12]{};
                const uint16_t sof = static_cast<uint16_t>((nowMicroframes() >> 3) & 0x7ffu);
                sheng_uvc::buildPayloadHeader(hdr, fid, isEof, framePts, sof);

                uint32_t xfer = 0;
                if (buf && reqLen >= kHeaderBytes) {
                    buf->writeBytes(0, hdr, kHeaderBytes);
                    if (payload > 0) buf->writeBytes(kHeaderBytes, yuy2Buf + frameOff, payload);
                    xfer = kHeaderBytes + payload;
                }
                frameOff += payload;
                if (isEof) gUvcStats.bulkFramesSent++;

                uvc_req_set_status(qr.req, kIOReturnSuccess);
                uvc_req_set_bytes_transferred(qr.req, xfer);
                uvc_req_set_timestamp(qr.req, mach_absolute_time());
                doneReqs[nDone++] = qr.req;
            }
            if (nDone > 0) {
                completeReqBatchOnWorkLoop(doneReqs, nDone);
            }
        }

        if (openCam < kCamCount) {
            qcom_camera_stop(openCam);
            gUvcStats.streamCloses++;
        }

        IOLockLock(qLock);
        streamerRunning = false;
        IOLockUnlock(qLock);
    }
};

OSDefineMetaClassAndStructors(ShengVirtualUvcController, AppleUSBHostController)

extern "C" void sheng_virtual_uvc_static_init(void) __asm__("__GLOBAL__sub_I_ShengVirtualUvc.cpp");

static ShengVirtualUvcController *gUvcController;

extern "C" void sheng_uvc_start(void)
{
    uint32_t expected = 0;
    if (!__atomic_compare_exchange_n(&gUvcStarted, &expected, 1u, false, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE))
        return;

    gUvcStats.stage = 1;
    uint32_t portCount = 0;
    if (camIsProbed(kCamRear))  portCount++;
    if (camIsProbed(kCamFront)) portCount++;
    if (portCount == 0) {
        gUvcStats.stage = 2; // No physical camera sensors answered probe; skip publishing ghost UVC nodes.
        return;
    }

    (void)OSKextLoadKextWithIdentifier("com.apple.driver.usb.AppleUSBCommon");
    (void)OSKextLoadKextWithIdentifier("com.apple.iokit.IOUSBHostFamily");
    void *handle = OSMetaClass::preModLoad(g_kernel_kmod_info.name);
    if (!handle) { gUvcStats.stage = 91; return; }
    sheng_virtual_uvc_static_init();
    if (OSMetaClass::postModLoad(handle)) { gUvcStats.stage = 92; return; }

    IOService *platform = IOService::getPlatform();
    if (!platform) { gUvcStats.stage = 3; return; }

    IOService *nub = new IOService;
    if (!nub || !nub->init()) { OSSafeReleaseNULL(nub); gUvcStats.stage = 4; return; }
    nub->setName("sheng-virtual-uvc");
    if (!nub->attach(platform) || !nub->start(platform)) {
        nub->detach(platform);
        nub->release();
        gUvcStats.stage = 5;
        return;
    }
    static IOPMPowerState kNubStates[2] = {
        {1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0},
        {1, kIOPMDeviceUsable, kIOPMPowerOn, 0, 0, 0, 0, 0, 0, 0, 0, 0},
    };
    nub->PMinit();
    platform->joinPMtree(nub);
    if (nub->registerPowerDriver(nub, kNubStates, 2) == kIOReturnSuccess) {
        nub->makeUsable();
        nub->changePowerStateTo(1);
        nub->changePowerStateToPriv(1);
    }

    auto *hc = new ShengVirtualUvcController;
    if (!hc) { gUvcStats.stage = 6; return; }

    OSDictionary *props = OSDictionary::withCapacity(6);
    if (props) {
        OSData *pc = OSData::withBytes(&portCount, sizeof(portCount));
        OSNumber *loc = OSNumber::withNumber(0x05000000ULL, 32);
        if (pc)  { props->setObject("port-count", pc); pc->release(); }
        if (loc) { props->setObject("locationID", loc); loc->release(); }
    }

    if (!hc->init(props)) {
        OSSafeReleaseNULL(props);
        hc->release();
        gUvcStats.stage = 7;
        return;
    }
    OSSafeReleaseNULL(props);
    hc->numPorts = portCount;
    hc->setName("ShengVirtualUvcController");

    if (!hc->attach(nub)) {
        hc->release();
        gUvcStats.stage = 8;
        return;
    }
    if (!hc->start(nub)) {
        hc->detach(nub);
        hc->release();
        gUvcStats.stage = 9;
        return;
    }
    hc->registerService();
    gUvcController = hc;
    gUvcStats.stage = 10;

    // Balanced 3-step IOPM lifecycle if IOPMrootDomain has not transitioned the controller to state 3 yet.
    for (unsigned w = 0; w < 20 && hc->getPowerState() < 3; ++w) IOSleep(10);
    if (hc->getPowerState() < 3) {
        (void)hc->powerStateWillChangeTo(kIOPMPowerOn, 3, hc);
        gUvcStats.hcPwrRc = hc->setPowerState(3, hc);
        if (gUvcStats.hcPwrRc != kIOReturnSuccess && !nub->isOpen(hc)) {
            nub->open(hc);
            gUvcStats.hcPwrRc = hc->setPowerState(3, hc);
        }
        (void)hc->powerStateDidChangeTo(kIOPMPowerOn, 3, hc);
    } else {
        gUvcStats.hcPwrRc = kIOReturnSuccess;
    }
    IOSleep(40);

    // Serialize each virtual port's power-on -> reset -> device enumeration one at a time.
    for (uint32_t i = 0; i < kCamCount; ++i) {
        ShengVirtualUvcPort *p = hc->ports[i];
        if (!p) continue;
        IOReturn prc = kIOReturnSuccess;
        if (p->getPowerState() < 3) {
            (void)p->powerStateWillChangeTo(kIOPMPowerOn, 3, p);
            prc = p->setPowerState(3, p);
            (void)p->powerStateDidChangeTo(kIOPMPowerOn, 3, p);
        }
        if (i == 0) gUvcStats.p0PwrRc = prc;
        IOReturn rrc = uvc_port_reset(p, 0, 0);
        for (int wait = 0; wait < 25 && !p->createdDev && !hc->devByCam[p->camIdx]; ++wait) {
            if (wait == 10) {
                if (p->getPowerState() < 3) {
                    (void)p->powerStateWillChangeTo(kIOPMPowerOn, 3, p);
                    (void)p->setPowerState(3, p);
                    (void)p->powerStateDidChangeTo(kIOPMPowerOn, 3, p);
                }
                rrc = uvc_port_reset(p, 0, 0);
            }
            IOSleep(20);
        }
        if (i == 0) gUvcStats.p0ResetRc = rrc;
        else if (i == 1) gUvcStats.p1ResetRc = rrc;

        IOService *dev = p->createdDev ? p->createdDev : hc->devByCam[p->camIdx];
        if (!dev) continue;
        hc->devByCam[p->camIdx] = dev;
        dev->setProperty("Built-In", p->builtIn);
        IOReturn drc = kIOReturnSuccess;
        if (dev->getPowerState() < 2) {
            (void)dev->powerStateDidChangeTo(kIOPMPowerOn, 3, p);
            drc = dev->setPowerState(2, dev);
        }
        if (i == 0) gUvcStats.d0PwrRc = drc;
        else if (i == 1) gUvcStats.d1PwrRc = drc;
        IOSleep(80);
    }
    gUvcStats.stage = 11;
}

extern "C" size_t sheng_uvc_report(char *dst, size_t cap)
{
    if (!dst || !cap) return 0;
    const unsigned long hcPwr = gUvcController ? gUvcController->getPowerState() : 99ul;
    const unsigned long p0Pwr = (gUvcController && gUvcController->ports[0]) ? gUvcController->ports[0]->getPowerState() : 99ul;
    const int n = snprintf(dst, cap,
        "uvc: stage=%u pwr=%lu/%lu prc=0x%x/0x%x rrc=0x%x/0x%x drc=0x%x/0x%x ports=%u devs=%u pipes=%u "
        "ctrl=%u/%u probe=%u commit=%u bulk=%u frames=%u underruns=%u aborts=%u open=%u close=%u\n",
        gUvcStats.stage, hcPwr, p0Pwr,
        static_cast<unsigned>(gUvcStats.hcPwrRc), static_cast<unsigned>(gUvcStats.p0PwrRc),
        static_cast<unsigned>(gUvcStats.p0ResetRc), static_cast<unsigned>(gUvcStats.p1ResetRc),
        static_cast<unsigned>(gUvcStats.d0PwrRc), static_cast<unsigned>(gUvcStats.d1PwrRc),
        gUvcStats.portsCreated, gUvcStats.devicesCreated, gUvcStats.pipesCreated,
        gUvcStats.ctrlReqs, gUvcStats.ctrlDone, gUvcStats.uvcProbeReqs, gUvcStats.uvcCommitReqs,
        gUvcStats.bulkReqs, gUvcStats.bulkFramesSent, gUvcStats.bulkUnderruns, gUvcStats.bulkAborts,
        gUvcStats.streamOpens, gUvcStats.streamCloses);
    return n > 0 ? (static_cast<size_t>(n) < cap ? static_cast<size_t>(n) : cap - 1u) : 0u;
}
