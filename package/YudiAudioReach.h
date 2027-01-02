/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* SM8475 (yudi) AudioReach APM / PRM packet builder over GPR ("adsp_apps").
 * Targets Tertiary MI2S (LPAIF=0, I2S_TERTIARY=2, configurable SD0/SD1) for
 * 8x CS35L43 playback and LPAIF_RXTX CODEC_TX3 for 4x DMIC capture.
 */
#ifndef YUDI_AUDIOREACH_H
#define YUDI_AUDIOREACH_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define YAR_APM_IID                 1u
#define YAR_OP_GRAPH_OPEN           0x01001000u
#define YAR_OP_GRAPH_PREPARE        0x01001001u
#define YAR_OP_GRAPH_START          0x01001002u
#define YAR_OP_GRAPH_STOP           0x01001003u
#define YAR_OP_GRAPH_CLOSE          0x01001004u
#define YAR_OP_SET_CFG              0x01001006u
#define YAR_OP_MEM_MAP              0x0100100Cu
#define YAR_OP_MEM_UNMAP            0x0100100Du
#define YAR_OP_MEM_MAP_DONE         0x02001001u
#define YAR_OP_WRITE                0x0400100Au
#define YAR_OP_WRITE_DONE           0x05001004u
#define YAR_OP_READ                 0x0400100Bu
#define YAR_OP_READ_DONE            0x05001005u

#define YAR_MOD_WR_SHMEM            0x07001000u
#define YAR_MOD_RD_SHMEM            0x07001001u
#define YAR_MOD_PCM_CNV             0x07001003u
#define YAR_MOD_PCM_ENC             0x07001004u
#define YAR_MOD_PCM_DEC             0x07001005u
#define YAR_MOD_I2S_SINK            0x0700100Au
#define YAR_MOD_CODEC_DMA_SOURCE    0x07001024u

#define YAR_SG_PLAY                 0x4001u
#define YAR_SG_SPEAKER              0x4005u
#define YAR_SG_CAPTURE              0x4003u
#define YAR_SG_MIC                  0x4007u

#define YAR_IID_PLAY_SHMEM          0x6001u
#define YAR_IID_PLAY_DEC            0x6002u
#define YAR_IID_PLAY_CNV            0x6003u
#define YAR_IID_SPEAKER_I2S         0x6051u
#define YAR_IID_MIC_DMA             0x6070u
#define YAR_IID_CAP_CNV             0x6022u
#define YAR_IID_CAP_ENC             0x6023u
#define YAR_IID_CAP_SHMEM           0x6024u

#define YAR_PRM_IID                 2u
#define YAR_OP_PRM_REQUEST          0x0100100Fu
#define YAR_OP_PRM_RELEASE          0x01001010u
#define YAR_OP_PRM_REQUEST_DONE     0x02001002u
#define YAR_OP_PRM_RELEASE_DONE     0x02001003u

/* SM8475 audio_prm.h clock & HW vote IDs */
#define YAR_CLK_TER_MI2S_IBIT       0x104u
#define YAR_CLK_VA_CORE_MCLK        0x307u
#define YAR_CLK_TX_CORE_MCLK        0x30cu
#define YAR_HW_MACRO                1u
#define YAR_HW_DCODEC               2u

typedef struct {
    uint32_t rate;
    uint16_t bits;
    uint16_t channels;
} YArFormat;

typedef struct {
    uint32_t opcode, token, src_port;
    uint32_t result_opcode, status;
    uint32_t handle;
    uint64_t address;
    uint32_t data_bytes, offset;
} YArAnswer;

enum {
    YArUnknown = 0,
    YArBasicResult = 1,
    YArMapped = 2,
    YArWriteDone = 3,
    YArReadDone = 4,
    YArFrameworkState = 5,
    YArPrmDone = 6,
    YArBad = -1
};

#define YAR_PCM_CHANNEL_L           1u
#define YAR_PCM_CHANNEL_R           2u

int yar_playback_format_ok(const YArFormat *f);
uint32_t yar_open_speaker_device(uint8_t *out, uint32_t cap, uint32_t port, uint32_t token);
uint32_t yar_config_speaker_device(uint8_t *out, uint32_t cap, uint32_t port, uint32_t token,
                                   const YArFormat *f, uint32_t sd_line);
uint32_t yar_open_playback_stream(uint8_t *out, uint32_t cap, uint32_t port, uint32_t token);
uint32_t yar_config_playback_stream(uint8_t *out, uint32_t cap, uint32_t port, uint32_t token, const YArFormat *f);
uint32_t yar_config_playback_shmem(uint8_t *out, uint32_t cap, uint32_t port, uint32_t token, const YArFormat *f);
uint32_t yar_open_mic_device(uint8_t *out, uint32_t cap, uint32_t port, uint32_t token);
uint32_t yar_config_mic_device(uint8_t *out, uint32_t cap, uint32_t port, uint32_t token,
                               const YArFormat *f, uint32_t dma_intf, uint32_t channel_mask);
uint32_t yar_open_capture_stream(uint8_t *out, uint32_t cap, uint32_t port, uint32_t token);
uint32_t yar_config_capture_stream(uint8_t *out, uint32_t cap, uint32_t port, uint32_t token, const YArFormat *f);
uint32_t yar_graph_command(uint8_t *out, uint32_t cap, uint32_t port, uint32_t token, uint32_t opcode, uint32_t sg);
uint32_t yar_map(uint8_t *out, uint32_t cap, uint32_t port, uint32_t token, uint64_t address, uint32_t bytes);
uint32_t yar_unmap(uint8_t *out, uint32_t cap, uint32_t port, uint32_t token, uint32_t handle);
uint32_t yar_write(uint8_t *out, uint32_t cap, uint32_t port, uint32_t token, uint64_t address, uint32_t handle, uint32_t bytes);
uint32_t yar_read(uint8_t *out, uint32_t cap, uint32_t port, uint32_t token, uint64_t address, uint32_t handle, uint32_t bytes);
uint32_t yar_prm_clock(uint8_t *out, uint32_t cap, uint32_t port, uint32_t token, uint32_t clock_id, uint32_t hz, uint32_t attr);
uint32_t yar_prm_vote(uint8_t *out, uint32_t cap, uint32_t port, uint32_t token, uint32_t block, int enable);
int yar_parse(const uint8_t *in, uint32_t length, YArAnswer *a);

#ifdef __cplusplus
}
#endif

#endif /* YUDI_AUDIOREACH_H */
