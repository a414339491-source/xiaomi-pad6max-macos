/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * YudiCameraProbe.cpp - Board entry for Xiaomi Pad 6 Max 14 (yudi, SM8475)
 * Titan 680 CAMSS: Front Sony IMX596, Rear Samsung S5KJN1, Depth SC202CS.
 *
 * cam=1 starts this worker. cam-lazy=1 (default) pre-arms apps-SMMU IFE bypass
 * so Hexagon CDSP can start later without SMMU mutation. Virtual UVC nodes are
 * published only after a real CCI sensor-ID probe; unread sensors stay hidden.
 */
#include <IOKit/IOLib.h>
#include <kern/thread.h>
#include <pexpert/pexpert.h>
#include "QcomCameraDarwin.h"
#include "YudiCamTopology.h"

#if defined(XNU_TARGET_OS_OSX) && XNU_TARGET_OS_OSX
extern "C" void sheng_uvc_start(void);

static void cameraWorker(void *, wait_result_t)
{
    IOSleep(5000);
    unsigned lazy = 1u;
    PE_parse_boot_argn("cam-lazy", &lazy, sizeof(lazy));
    if (lazy) {
        const int smmu_rc = qcom_camera_prepare_smmu_only();
        if (smmu_rc != 0) {
            IOLog("[YUDI-CAM] SMMU pre-arm failed rc=%d; camera stays offline\n", smmu_rc);
            thread_terminate(current_thread());
            return;
        }
    }

    const int probe_rc = qcom_camera_probe();
    if (probe_rc != 0) {
        IOLog("[YUDI-CAM] Titan 680 probe failed rc=%d; refusing UVC publish\n", probe_rc);
        thread_terminate(current_thread());
        return;
    }

    QcomCameraInfo info{};
    qcom_camera_get_info(&info);
    const bool front_ok = info.front_probed &&
        yudi_cam_sensor_id_ok(info.front_chip_id, YUDI_CAM_FRONT_CHIP_ID) == 0;
    const bool rear_ok = info.rear_probed &&
        yudi_cam_sensor_id_ok(info.rear_chip_id, YUDI_CAM_REAR_CHIP_ID) == 0;
    if (info.front_probed && !front_ok) {
        IOLog("[YUDI-CAM] front chip id 0x%x != IMX596 0x%x\n",
              info.front_chip_id, YUDI_CAM_FRONT_CHIP_ID);
    }
    if (info.rear_probed && !rear_ok) {
        IOLog("[YUDI-CAM] rear chip id 0x%x != S5KJN1 0x%x\n",
              info.rear_chip_id, YUDI_CAM_REAR_CHIP_ID);
    }
    if (!front_ok && !rear_ok) {
        IOLog("[YUDI-CAM] no IMX596/S5KJN1 answered CCI probe; UVC stays unpublished\n");
        thread_terminate(current_thread());
        return;
    }

    IOLog("[YUDI-CAM] probe ok front=%u(id=0x%x) rear=%u(id=0x%x); publishing UVC\n",
          front_ok ? 1u : 0u, info.front_chip_id, rear_ok ? 1u : 0u, info.rear_chip_id);
    sheng_uvc_start();
    thread_terminate(current_thread());
}
#endif

extern "C" void sheng_camera_probe(void)
{
#if defined(XNU_TARGET_OS_OSX) && XNU_TARGET_OS_OSX
    unsigned enabled = 1;
    PE_parse_boot_argn("cam", &enabled, sizeof(enabled));
    if (!enabled) return;
    thread_t thread = nullptr;
    if (kernel_thread_start(cameraWorker, nullptr, &thread) == KERN_SUCCESS) {
        thread_deallocate(thread);
    }
#else
    unsigned enabled = 0;
    PE_parse_boot_argn("cam", &enabled, sizeof(enabled));
    if (!enabled) return;
    (void)qcom_camera_probe();
#endif
}
