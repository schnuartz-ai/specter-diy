"""Exercise the actual C display-update fault path with injected failures."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


def c_function(source, declaration):
    start = source.index(declaration)
    first = source.index("{", start)
    depth = 1
    for pos in range(first + 1, len(source)):
        if source[pos] == "{":
            depth += 1
        elif source[pos] == "}":
            depth -= 1
            if depth == 0:
                return source[start:pos + 1]
    raise ValueError("unclosed C function")


class DisplayFaultGuardTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("gcc"), "native C compiler required")
    def test_fault_resets_before_queued_touch_can_run(self):
        source = (Path(__file__).resolve().parents[2] / "f469-disco/usermods/udisplay_f469/display.c").read_text()
        reset = c_function(source, "static void display_fault_reset(void)")
        update = c_function(source, "STATIC mp_obj_t display_update(mp_obj_t dt_obj)")
        harness = r'''
#include <setjmp.h>
#include <stdint.h>
#include <stdlib.h>
typedef void *mp_obj_t;
#define STATIC static
static mp_obj_t mp_const_none;
static jmp_buf reset_target;
static int healthy = 1, present = 1, irq_disabled, queued_touch, returned;
static uint32_t mp_obj_get_int(mp_obj_t value) { return 30; }
static int tft_healthy(void) { return healthy; }
static void lv_tick_inc(uint32_t dt) { (void)dt; }
static void lv_task_handler(void) { queued_touch = 1; }
static int tft_present(void) { return present; }
static void __disable_irq(void) { irq_disabled = 1; }
static void NVIC_SystemReset(void) { longjmp(reset_target, 1); }
''' + reset + "\n" + update + r'''
int main(void) {
    present = 0;
    if (!setjmp(reset_target)) { display_update(0); returned = 1; }
    if (returned || !queued_touch || !irq_disabled) return 1;
    queued_touch = irq_disabled = returned = 0;
    healthy = 0;
    if (!setjmp(reset_target)) { display_update(0); returned = 1; }
    if (returned || queued_touch || !irq_disabled) return 2;
    return 0;
}
'''
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "guard.c"
            binary = Path(tmp) / "guard"
            path.write_text(harness)
            subprocess.run(["gcc", "-std=c99", "-Wall", "-Werror", str(path), "-o", str(binary)], check=True)
            subprocess.run([str(binary)], check=True)

    @unittest.skipUnless(shutil.which("gcc"), "native C compiler required")
    def test_dirty_regions_sync_after_vsync_with_correct_strides(self):
        root = Path(__file__).resolve().parents[2] / "f469-disco/usermods"
        driver = (root / "udisplay_f469/lv_stm_hal/lv_stm_hal.c").read_text()
        bsp = (root / "udisplay_f469/BSP_DISCO_F469NI/Drivers/BSP/STM32469I-Discovery/stm32469i_discovery_lcd.c").read_text()
        harness = r'''
#include <stdint.h>
#include <string.h>
#include <assert.h>
#include "dirty_regions.h"
#define FRAME_A F469_SDRAM_FRAME_A
#define FRAME_B F469_SDRAM_FRAME_B
#define LCD_OK 0
#define LCD_ERROR 1
#define HAL_OK 0
#define LTDC_SRCR_VBR 2u
#define LTDC_ACTIVE_LAYER_BACKGROUND 0
typedef struct { uint32_t SRCR; } registers_t;
typedef struct { registers_t *Instance; } LTDC_HandleTypeDef;
static registers_t regs;
static LTDC_HandleTypeDef hltdc_eval = {&regs};
static uint32_t front_fb = FRAME_A, back_fb = FRAME_B;
static uint32_t scanout = FRAME_A, pending, ticks, copied_pixels;
static int display_fault, timeout, dma_fail;
static f469_dirty_regions_t dirty;
static uint32_t frames[2][F469_LCD_WIDTH * F469_LCD_HEIGHT];

static int HAL_LTDC_SetAddress_NoReload(LTDC_HandleTypeDef *h, uint32_t address, int layer) {
    (void)h; (void)layer;
    pending = address;
    return HAL_OK;
}
static void __DSB(void) {}
static uint32_t HAL_GetTick(void) {
    if (regs.SRCR && !timeout) {
        scanout = pending;
        regs.SRCR = 0;
    }
    return ++ticks;
}
static uint32_t BSP_LCD_GetXSize(void) { return F469_LCD_WIDTH; }
static uint32_t BSP_LCD_GetYSize(void) { return F469_LCD_HEIGHT; }

static unsigned frame_index(uint32_t address) {
    assert(address == FRAME_A || address == FRAME_B);
    return address == FRAME_A ? 0u : 1u;
}
static uint8_t LL_CopyARGB8888(void *src, void *dst, uint32_t width,
                              uint32_t height, uint32_t input_offset, uint32_t output_offset) {
    uint32_t s = (uint32_t)(uintptr_t)src, d = (uint32_t)(uintptr_t)dst;
    uint32_t sb = s < FRAME_B ? FRAME_A : FRAME_B;
    uint32_t db = d < FRAME_B ? FRAME_A : FRAME_B;
    assert(!regs.SRCR && sb == scanout && db != scanout);
    assert(input_offset == F469_LCD_WIDTH - width);
    assert(output_offset == F469_LCD_WIDTH - width);
    if (dma_fail) return LCD_ERROR;
    uint32_t so = (s - sb) / 4u, doff = (d - db) / 4u;
    for (uint32_t row = 0; row < height; ++row) {
        assert(so + width <= F469_LCD_WIDTH * F469_LCD_HEIGHT);
        assert(doff + width <= F469_LCD_WIDTH * F469_LCD_HEIGHT);
        memcpy(&frames[frame_index(db)][doff], &frames[frame_index(sb)][so], width * 4u);
        so += width + input_offset;
        doff += width + output_offset;
    }
    copied_pixels += width * height;
    return LCD_OK;
}
''' + "\n".join((
            c_function(bsp, "uint8_t BSP_LCD_CopyFramebufferRect("),
            c_function(driver, "static int copy_front_to_back(void)"),
            c_function(driver, "int tft_reset_buffers(void)"),
            c_function(driver, "int tft_present(void)"),
        )) + r'''
static void paint(int x1, int y1, int x2, int y2, uint32_t value) {
    assert(f469_dirty_add(&dirty, x1, y1, x2, y2));
    for (int y = y1; y <= y2; ++y)
        for (int x = x1; x <= x2; ++x)
            frames[frame_index(back_fb)][y * F469_LCD_WIDTH + x] = value;
}
static void assert_synced(void) {
    assert(memcmp(frames[0], frames[1], sizeof(frames[0])) == 0);
    assert(dirty.count == 0);
}
int main(void) {
    assert(F469_SDRAM_PROOF_START == 0xC02EE000u);
    assert(F469_SDRAM_DRAW_START == 0xC03EE000u);
    assert(F469_SDRAM_RAMDISK_START == 0xC03FC800u);
    assert(tft_reset_buffers());
    assert_synced();
    copied_pixels = 0;
    paint(10, 12, 19, 21, 1);
    paint(100, 100, 104, 104, 2);
    assert(tft_present());
    assert_synced();
    assert(copied_pixels == 125u);
    copied_pixels = 0;
    paint(0, 0, 9, 9, 3);
    paint(5, 5, 14, 14, 4);
    assert(tft_present());
    assert_synced();
    assert(copied_pixels == 225u);
    copied_pixels = 0;
    for (unsigned i = 0; i <= F469_DIRTY_CAPACITY; ++i)
        paint(20 + i * 3, 30, 20 + i * 3, 30, i + 5);
    assert(tft_present());
    assert_synced();
    assert(copied_pixels == F469_LCD_WIDTH * F469_LCD_HEIGHT);
    copied_pixels = 0;
    assert(tft_present() && copied_pixels == 0);
    assert(!f469_dirty_add(&dirty, -1, 0, 0, 0));
    assert(!f469_dirty_add(&dirty, 0, 0, F469_LCD_WIDTH, 0));
    assert(BSP_LCD_CopyFramebufferRect(front_fb, back_fb, UINT32_MAX, 0, 1, 1) == LCD_ERROR);
    paint(0, 0, 0, 0, 123);
    timeout = 1;
    assert(!tft_present() && display_fault && copied_pixels == 0);
    assert(!tft_present() && copied_pixels == 0);
    timeout = 0;
    regs.SRCR = 0;
    display_fault = 0;
    dma_fail = 1;
    assert(!tft_present() && display_fault && copied_pixels == 0);
    return 0;
}
'''
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "dirty.c"
            binary = Path(tmp) / "dirty"
            source.write_text(harness)
            subprocess.run([
                "gcc", "-std=c99", "-Wall", "-Werror", "-Wno-int-to-pointer-cast",
                "-I", str(root / "sdram"), "-I", str(root / "udisplay_f469/lv_stm_hal"),
                str(source), "-o", str(binary),
            ], check=True)
            subprocess.run([str(binary)], check=True)
