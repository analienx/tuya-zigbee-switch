"""Run the v0160 acquisition overlay against the pinned sensor driver."""

import ctypes
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from next_candidate_overlay import lux_source


PORT = """
#include <stdint.h>
typedef uint8_t u8;
typedef uint32_t u32;
#define USE_SENSOR_LX 1
#define ZCL_ILLUMINANCE_LEVEL_SENSING 1
#define GPIO_ILLUMI_ON 3
#define GPIO_ILLUMI_ADC 4
#define ILLUMI_POWER_ON 1
#define GPIO_ADC_PULL 1
#define PM_PIN_UP_DOWN_FLOAT 0
#define SHL_ADC_ILLUMI 4
#define sws_printf(...) ((void)0)

enum { ILSC_NONE, ILSC_BELOW_TARGET, ILSC_ON_TARGET, ILSC_ABOVE_TARGET };
struct {
    struct { uint16_t z, k; } cfg;
    uint16_t TargetLevelzLx, measuredVal;
    u8 levelStatus;
} g_zcl_illuminanceAttrs = {{29400, 3000}, 13000, 0xffff, ILSC_NONE};
u32 adc_average, light_input, rtcMs;
unsigned pin, output, pull, channel;
void gpio_write(int id, int value) { (void)id; pin = value; }
void gpio_set_output_en(int id, int value) { (void)id; output = value; }
void gpio_setup_up_down_resistor(int id, int value) { (void)id; pull = value; }
void battery_detect(int flag) { (void)flag; }
void adc_channel_init(int value) { channel = value; }
u32 get_adc_mv(int flag) { (void)flag; return light_input; }
/* Conversion boundary. Driver tests cover the input and sentinel, not lux accuracy. */
u32 calk_10000_log10(u32 value) { return value ? value + 10000 : 0; }

void setup_sample(u32 supply, u32 light, u32 coefficient) {
    adc_average = supply; light_input = light;
    g_zcl_illuminanceAttrs.cfg.k = coefficient;
}
unsigned measured(void) { return g_zcl_illuminanceAttrs.measuredVal; }
unsigned level(void) { return g_zcl_illuminanceAttrs.levelStatus; }
unsigned cleaned_up(void) { return !(pin || output || pull) && channel == SHL_ADC_ILLUMI; }
"""


@unittest.skipUnless(os.environ.get('ZG204ZL_SOURCE'), 'needs pinned upstream driver')
class LuxAcquisition(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        root = Path(temp.name)
        sensor = Path(os.environ['ZG204ZL_SOURCE']) / 'src/sensor_lx.c'
        patched = lux_source(sensor.read_text())
        driver = '\n'.join(line for line in patched.splitlines() if not line.startswith('#include '))
        unit = root / 'driver.c'
        unit.write_text(PORT + '\n' + driver)
        library = root / 'driver.so'
        subprocess.run(['cc', '-shared', '-fPIC', '-std=c99', '-Os', '-Wall', '-Wextra',
                        '-Werror', '-fsanitize=undefined', '-fno-sanitize-recover=all',
                        str(unit), '-o', str(library)], check=True)
        cls.driver = ctypes.CDLL(str(library))
        cls.diag = (ctypes.c_uint8 * 9).in_dll(cls.driver, 'zg_lux_diag')
        cls.clock = ctypes.c_uint32.in_dll(cls.driver, 'rtcMs')
        cls.sample_at = ctypes.c_uint32.in_dll(cls.driver, 'zg_lux_sample_ms')

    def test_acquisition_status_and_cleanup(self):
        for supply, light, coefficient, expected, invalid in (
                (0, 0, 3000, 3, True), (4000, 3300, 0, 3, True),
                (4000, 4000, 3000, 4, True), (4000, 5000, 3000, 4, True),
                (4000, 0, 3000, 2, False), (4000, 3000, 3000, 2, False),
                (4000, 3700, 3000, 1, False)):
            with self.subTest(supply=supply, light=light, coefficient=coefficient):
                self.clock.value += 20000
                self.driver.setup_sample(supply, light, coefficient)
                self.assertEqual(self.driver.read_illumi_sensor(), 0)
                self.assertEqual(self.driver.cleaned_up(), 1)
                self.assertEqual(self.sample_at.value, self.clock.value)
                self.assertEqual(list(self.diag[:3]), [8, 1, expected])
                self.assertEqual(int.from_bytes(self.diag[3:5], 'little'), supply)
                self.assertEqual(int.from_bytes(self.diag[5:7], 'little'), light)
                if invalid:
                    self.assertEqual((self.driver.measured(), self.driver.level()), (0xffff, 0))
                elif expected == 2:
                    self.assertEqual(self.driver.measured(), 0)
                else:
                    self.assertGreater(self.driver.measured(), 0)
                    self.assertNotEqual(self.driver.measured(), 0xffff)

