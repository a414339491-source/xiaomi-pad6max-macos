// SPDX-License-Identifier: BSD-2-Clause-Patent
// Native landscape 2880x1800 120Hz Apple Silicon Startup Options state machine & blitter.
// Pure C header so both freestanding ARM64 StartStage and host C tests run identical code.
#ifndef YUDI_START_MENU_H
#define YUDI_START_MENU_H
#include "StartMenuArt.h"

enum { SM_MACOS = 0, SM_ANDROID = 1, SM_SETUP = 2, SM_SYSTEMS = 3 };
enum { SM_KEY_UP = 1u << 0, SM_KEY_DOWN = 1u << 1, SM_KEY_POWER = 1u << 2 };
enum { SM_STEP_MS = 8 };   // 120Hz cadence (8 ms per tick)
enum { SM_NO_FINGER = -1, SM_HIT_PILL = SM_SYSTEMS, SM_ELSEWHERE = SM_SYSTEMS + 1 };

struct sm_panel {
  volatile unsigned *pixels;
  unsigned stride;   // pixels per row (2880 for yudi native landscape)
};

// 64-bit burst fill for WRITE_COMBINE framebuffer performance.
static inline void sm_fill_span(volatile unsigned *dst, unsigned count, unsigned color) {
  const unsigned long long pair = ((unsigned long long)color << 32) | (unsigned long long)color;
  while (count && (((unsigned long)dst) & 7u)) {
    *dst++ = color;
    --count;
  }
  volatile unsigned long long *dst64 = (volatile unsigned long long *)dst;
  while (count >= 2u) {
    *dst64++ = pair;
    count -= 2u;
  }
  dst = (volatile unsigned *)dst64;
  if (count) *dst = color;
}

static inline void sm_fill_rect(const struct sm_panel *panel, unsigned x, unsigned y,
                                unsigned w, unsigned h, unsigned rgb) {
  if (!panel || !panel->pixels) return;
  const unsigned color = 0xff000000u | (rgb & 0x00ffffffu);
  for (unsigned row = 0; row < h && y + row < SM_HEIGHT; ++row) {
    const unsigned max_w = (x < SM_WIDTH) ? (SM_WIDTH - x) : 0u;
    const unsigned span = w < max_w ? w : max_w;
    if (span) sm_fill_span(panel->pixels + (unsigned long)(y + row) * panel->stride + x, span, color);
  }
}

static inline void sm_draw(const struct sm_panel *panel, const struct sm_picture *picture) {
  if (!panel || !panel->pixels || !picture) return;
  unsigned x = 0, y = 0;
  for (unsigned at = 0; at + 1u < picture->size; at += 2u) {
    const unsigned color = 0xff000000u | smPalette[picture->runs[at + 1u]];
    unsigned count = picture->runs[at];
    while (count && y < picture->height) {
      const unsigned avail = picture->width - x;
      const unsigned chunk = count < avail ? count : avail;
      sm_fill_span(panel->pixels + (unsigned long)(picture->y + y) * panel->stride + (picture->x + x), chunk, color);
      x += chunk;
      count -= chunk;
      if (x == picture->width) {
        x = 0;
        ++y;
      }
    }
  }
}

struct sm_state {
  int chosen;            // currently focused item (SM_MACOS..SM_SETUP)
  unsigned have;         // bitmask of present systems
  unsigned keys;         // previous debounced key mask
  unsigned released;     // 1 once all keys have been observed released
  unsigned key_acted;    // 1 if current key press already handled (edge-triggered)
  int finger;            // previous debounced touch hit
  int touched;           // where current touch gesture started
  unsigned auto_total_ms;// initial auto-boot timeout (default 5000 ms)
  unsigned auto_ms;      // remaining auto-boot countdown in ms
  unsigned auto_paused;  // 1 once user interacts or timeout_ms == 0
  unsigned last_bar_px;  // cached bar width in pixels for minimal redraw
};

static inline void sm_draw_bar(const struct sm_panel *panel, struct sm_state *state) {
  if (state->auto_paused || state->auto_total_ms == 0u) {
    if (state->last_bar_px != ~0u) {
      sm_fill_rect(panel, SM_BAR_X, SM_BAR_Y, SM_BAR_W, SM_BAR_H, SM_BG);
      state->last_bar_px = ~0u;
    }
    return;
  }
  const unsigned fill_px = (unsigned)(((unsigned long long)SM_BAR_W * state->auto_ms) / state->auto_total_ms);
  if (fill_px == state->last_bar_px) return;
  sm_fill_rect(panel, SM_BAR_X, SM_BAR_Y, fill_px, SM_BAR_H, 0xffffffu);
  if (fill_px < SM_BAR_W) {
    sm_fill_rect(panel, SM_BAR_X + fill_px, SM_BAR_Y, SM_BAR_W - fill_px, SM_BAR_H, 0x262629u);
  }
  state->last_bar_px = fill_px;
}

static inline void sm_draw_at(const struct sm_panel *panel, const struct sm_picture *picture, unsigned dst_x, unsigned dst_y) {
  if (!panel || !panel->pixels || !picture) return;
  unsigned x = 0, y = 0;
  for (unsigned at = 0; at + 1u < picture->size; at += 2u) {
    const unsigned color = 0xff000000u | smPalette[picture->runs[at + 1u]];
    unsigned count = picture->runs[at];
    while (count && y < picture->height) {
      const unsigned avail = picture->width - x;
      const unsigned chunk = count < avail ? count : avail;
      sm_fill_span(panel->pixels + (unsigned long)(dst_y + y) * panel->stride + (dst_x + x), chunk, color);
      x += chunk;
      count -= chunk;
      if (x == picture->width) {
        x = 0;
        ++y;
      }
    }
  }
}

// Native Apple Silicon entering/loading transition: pure #000000 canvas, ONLY the chosen
// aluminum disk/gear icon centered horizontally, and a crisp 10px minimalist white progress bar.
static inline void sm_draw_entering(const struct sm_panel *panel, int system, unsigned pct, int clear_bg) {
  static const struct sm_picture *const icons[SM_SYSTEMS] = {&smMacos, &smAndroid, &smSetup};
  if (system < 0 || system >= SM_SYSTEMS) system = SM_MACOS;
  if (pct > 100u) pct = 100u;
  if (clear_bg) {
    sm_fill_rect(panel, 0, 0, SM_WIDTH, SM_HEIGHT, SM_BG);
    const struct sm_picture *pic = icons[system];
    sm_draw_at(panel, pic, (SM_WIDTH - pic->width) / 2u, pic->y);
  }
  const unsigned fill_px = (SM_BAR_W * pct) / 100u;
  sm_fill_rect(panel, SM_BAR_X, SM_BAR_Y, fill_px, SM_BAR_H, 0xffffffu);
  if (fill_px < SM_BAR_W) {
    sm_fill_rect(panel, SM_BAR_X + fill_px, SM_BAR_Y, SM_BAR_W - fill_px, SM_BAR_H, 0x262629u);
  }
}

static inline void sm_draw_item(const struct sm_panel *panel, const struct sm_state *state, int system) {
  static const struct sm_picture *const items[SM_SYSTEMS][3] = {
    {&smMacos, &smMacos, &smMacosMarked},
    {&smAndroidNone, &smAndroid, &smAndroidMarked},
    {&smSetupNone, &smSetup, &smSetupMarked},
  };
  static const struct sm_picture *const pills[SM_SYSTEMS] = {&smPillMacos, &smPillAndroid, &smPillSetup};
  if (system < 0 || system >= SM_SYSTEMS) return;
  const int present = (int)((state->have >> system) & 1u);
  const int active = present && (state->chosen == system);
  sm_draw(panel, items[system][present ? (1 + active) : 0]);
  if (active) {
    sm_draw(panel, pills[system]);
  } else {
    sm_fill_rect(panel, pills[system]->x, pills[system]->y, pills[system]->width, pills[system]->height, SM_BG);
  }
}

static inline void sm_focus(struct sm_state *state, const struct sm_panel *panel, int system) {
  if (system < 0 || system >= SM_SYSTEMS || !((state->have >> system) & 1u)) return;
  const int before = state->chosen;
  if (system == before) return;
  state->chosen = system;
  if (before >= 0) sm_draw_item(panel, state, before);
  sm_draw_item(panel, state, system);
}

static inline int sm_next_system(unsigned have, int cur, int dir) {
  for (int step = 1; step <= SM_SYSTEMS; ++step) {
    const int cand = (cur + dir * step + SM_SYSTEMS * 2) % SM_SYSTEMS;
    if ((have >> cand) & 1u) return cand;
  }
  return cur;
}

static inline void sm_begin(struct sm_state *state, const struct sm_panel *panel,
                            unsigned have, int default_sys, unsigned timeout_ms) {
  state->have = have | (1u << SM_MACOS);
  state->chosen = (default_sys >= 0 && default_sys < SM_SYSTEMS && ((state->have >> default_sys) & 1u))
                      ? default_sys
                      : SM_MACOS;
  state->keys = 0;
  state->released = 0;
  state->key_acted = 0;
  state->finger = SM_ELSEWHERE;
  state->touched = SM_ELSEWHERE;
  state->auto_total_ms = timeout_ms;
  state->auto_ms = timeout_ms;
  state->auto_paused = (timeout_ms == 0u) ? 1u : 0u;
  state->last_bar_px = SM_BAR_W + 1u;

  sm_fill_rect(panel, 0, 0, SM_WIDTH, SM_HEIGHT, SM_BG);
  for (int s = 0; s < SM_SYSTEMS; ++s) sm_draw_item(panel, state, s);
  sm_draw(panel, &smNoteHint);
  sm_draw_bar(panel, state);
}

// Hit-tests native landscape (x, y) against items and the active white pill "继续" button.
static inline int sm_hit(const struct sm_state *state, unsigned x, unsigned y) {
  static const struct sm_picture *const items[SM_SYSTEMS] = {&smMacos, &smAndroid, &smSetup};
  static const struct sm_picture *const pills[SM_SYSTEMS] = {&smPillMacos, &smPillAndroid, &smPillSetup};
  if (state->chosen >= 0 && state->chosen < SM_SYSTEMS) {
    const struct sm_picture *pill = pills[state->chosen];
    if (x >= pill->x && x - pill->x < pill->width && y >= pill->y && y - pill->y < pill->height) {
      return SM_HIT_PILL;
    }
  }
  for (int s = 0; s < SM_SYSTEMS; ++s) {
    if (((state->have >> s) & 1u) &&
        x >= items[s]->x && x - items[s]->x < items[s]->width &&
        y >= items[s]->y && y - items[s]->y < items[s]->height) {
      return s;
    }
  }
  return SM_ELSEWHERE;
}

// Advances the 120Hz (8 ms) menu state machine. Returns 1 when state->chosen is confirmed to boot.
static inline int sm_step(struct sm_state *state, const struct sm_panel *panel, unsigned keys, int finger) {
  const int same_keys = (keys == state->keys);
  const int same_finger = (finger == state->finger);
  state->keys = keys;
  state->finger = finger;

  if (!keys) {
    state->released = 1;
    state->key_acted = 0;
  } else if (keys & (keys - 1u)) {
    state->released = 0;
    state->key_acted = 1;
  } else if (state->released && same_keys && !state->key_acted) {
    state->key_acted = 1;
    state->auto_paused = 1;
    sm_draw_bar(panel, state);
    if (keys == SM_KEY_UP) {
      sm_focus(state, panel, sm_next_system(state->have, state->chosen, -1));
      return 0;
    }
    if (keys == SM_KEY_DOWN) {
      sm_focus(state, panel, sm_next_system(state->have, state->chosen, +1));
      return 0;
    }
    if (keys == SM_KEY_POWER) {
      return 1;
    }
  }

  if (same_finger) {
    if (finger == SM_NO_FINGER) {
      if (state->touched == SM_HIT_PILL) {
        state->touched = SM_NO_FINGER;
        return 1;
      }
      if (state->touched >= 0 && state->touched < SM_SYSTEMS) {
        const int target = state->touched;
        state->touched = SM_NO_FINGER;
        if (target == state->chosen) {
          return 1;   // second tap on already-focused item confirms
        }
        sm_focus(state, panel, target);
        return 0;
      }
      state->touched = SM_NO_FINGER;
    } else if (state->touched == SM_NO_FINGER) {
      state->touched = finger;
      if (finger != SM_ELSEWHERE) {
        state->auto_paused = 1;
        sm_draw_bar(panel, state);
      }
    }
  }

  if (!state->auto_paused && state->auto_total_ms > 0u) {
    if (state->auto_ms <= SM_STEP_MS) {
      state->auto_ms = 0u;
      sm_draw_bar(panel, state);
      return 1;
    }
    state->auto_ms -= SM_STEP_MS;
    sm_draw_bar(panel, state);
  }
  return 0;
}

#endif
