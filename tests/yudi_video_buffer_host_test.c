/* SPDX-License-Identifier: GPL-2.0-only */
/* 4K60 Iris2 decoder buffer ceilings: NV12/P010 output, COMV, VP9 persist. */
#include <stdio.h>
#include <stdlib.h>
#include "QcomIrisBuffers.h"

#define CHECK(x) do { if (!(x)) { fprintf(stderr, "buffer_host: FAILED %s:%d: %s\n", __FILE__, __LINE__, #x); abort(); } } while (0)

static struct qcom_iris_buffer_query query(enum qcom_iris_codec codec, int ten_bit)
{
    struct qcom_iris_buffer_query q = {0};
    q.codec = codec;
    q.src_width = codec == QcomIrisCodecH264 ? 3840 : 3840;
    q.src_height = 2176;
    q.dst_width = 3840;
    q.dst_height = 2176;
    q.crop_width = 3840;
    q.crop_height = 2160;
    q.fw_min_count = 8;
    q.output_min_count = 8;
    q.num_vpp_pipe = 2;
    q.ten_bit = ten_bit;
    q.max_mbpf = (4096 * 4096) / 256;
    q.stage = 2;
    return q;
}

int main(void)
{
    const enum qcom_iris_codec codecs[] = {QcomIrisCodecH264, QcomIrisCodecHevc, QcomIrisCodecVp9};
    for (unsigned i = 0; i < 3; ++i) {
        struct qcom_iris_buffer_query nv12 = query(codecs[i], 0);
        struct qcom_iris_buffer_query p010 = query(codecs[i], 1);
        const uint32_t out8 = qcom_iris_buffer_size(&nv12, QcomIrisBufOutput);
        const uint32_t out10 = qcom_iris_buffer_size(&p010, QcomIrisBufOutput);
        const uint32_t in = qcom_iris_buffer_size(&nv12, QcomIrisBufInput);
        const uint32_t comv = qcom_iris_buffer_size(&nv12, QcomIrisBufComv);
        const uint32_t persist = qcom_iris_buffer_size(&nv12, QcomIrisBufPersist);
        CHECK(out8 >= 3840u * 2176u * 3u / 2u);
        CHECK(out10 > out8);
        CHECK(in > 0);
        /* VP9 COMV lives in the persist buffer on Iris, not a separate COMV allocation. */
        CHECK(codecs[i] == QcomIrisCodecVp9 ? persist > 0 : comv > 0);
        CHECK(persist > 0);
        CHECK(qcom_iris_buffer_count(&nv12, QcomIrisBufOutput) >= 4);
    }

    /* HEVC encoder bitstream headroom (+25%) vs H.264 encoder bitstream size */
    struct qcom_iris_buffer_query enc264 = {0};
    enc264.encoder = true;
    enc264.codec = QcomIrisCodecH264;
    enc264.src_width = 1280;
    enc264.src_height = 720;
    enc264.dst_width = 1280;
    enc264.dst_height = 720;
    enc264.crop_width = 1280;
    enc264.crop_height = 720;
    enc264.num_vpp_pipe = 2;
    enc264.frame_rc = 1;
    struct qcom_iris_buffer_query encHevc = enc264;
    encHevc.codec = QcomIrisCodecHevc;
    const uint32_t h264Out = qcom_iris_buffer_size(&enc264, QcomIrisBufOutput);
    const uint32_t hevcOut = qcom_iris_buffer_size(&encHevc, QcomIrisBufOutput);
    CHECK(h264Out > 0 && hevcOut > h264Out);
    CHECK(hevcOut >= h264Out + (h264Out >> 2) - 4096u);

    printf("yudi_video_buffer_host_test: 4K NV12/P010 COMV persist + HEVC enc headroom sizes ok\n");
    return 0;
}
