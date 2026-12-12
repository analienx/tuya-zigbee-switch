/* Compile the pinned SDK (with build-local runtime patch) in this TU.
 * Addresses passed as pointers by TC32 flash-copy are flash offsets, never
 * host pointers. */
#include "sdk.c"
#include <setjmp.h>
#include <stdio.h>

void hal_telink_counter_fault(u8 status) {
    (void)status;
    abort();
}
void hal_telink_counter_retry(void) {}

enum {
    BASE         = 0x7a000,
    CAPACITY     = 8192,
    META_ID      = 80,
    META_SIZE    = 64,
    CRIT_FIRST   = 81,
    CRIT_PAGES   = 10,
    TRANS_FIRST  = 91,
    TRANS_PAGES  = 4,
    PAGE_SIZE    = 152,
};

static u8 bank[CAPACITY], baseline[CAPACITY];
static unsigned operations, erases, programmed, cut, prefix_cut;
static jmp_buf power_cut;

static u8 *position(u32 addr, u32 len) {
    assert(addr >= BASE && addr <= BASE + CAPACITY &&
           len <= BASE + CAPACITY - addr);
    return bank + addr - BASE;
}
static void flash_read(u32 addr, u32 len, u8 *dst) {
    memcpy(dst, position(addr, len), len);
}
static void flash_write(u32 addr, u32 len, u8 *src) {
    u8 *dst = position(addr, len);
    bool interrupted = (++operations == cut);
    unsigned n = interrupted ? (len * prefix_cut / 2) : len;
    for (unsigned i = 0; i < n; i++) dst[i] &= src[i];
    programmed += n;
    if (interrupted) longjmp(power_cut, 1);
}
static bool flash_writeWithCheck(u32 addr, u32 len, u8 *src) {
    flash_write(addr, len, src);
    return !memcmp(position(addr, len), src, len);
}
static void flash_erase(u32 addr) {
    assert(!(addr % FLASH_SECTOR_SIZE));
    bool interrupted = (++operations == cut);
    memset(position(addr, FLASH_SECTOR_SIZE), 0xff,
           interrupted ? FLASH_SECTOR_SIZE * prefix_cut / 2 : FLASH_SECTOR_SIZE);
    erases++;
    if (interrupted) longjmp(power_cut, 1);
}

static void write_item(u8 id, unsigned len, u8 value) {
    u8 data[260];
    assert(len <= sizeof(data));
    memset(data, value, len);
    assert(nv_flashWriteNew(1, NV_MODULE_APP, id, (u16)len, data) == NV_SUCC);
}
static u8 read_item(u8 id, unsigned len) {
    u8 data[260];
    assert(len <= sizeof(data));
    assert(nv_flashReadNew(1, NV_MODULE_APP, id, (u16)len, data) == NV_SUCC);
    for (unsigned i = 1; i < len; ++i) assert(data[i] == data[0]);
    return data[0];
}

/* Actual worst-case BSEED PM socket APP-module items (exact firmware sizeof,
 * including 258-byte NV_ITEM_DEVICE_CONFIG, 35-byte NV_ITEM_RELAY_SCHEDULE,
 * legacy migration items 40/44/51, Client poll control 34, and 4 future
 * 16-byte reserve slots). */
static const struct { u8 id; u16 size; } settings[] = {
    {1, 4},   /* NV_ITEM_CURRENT_VERSION_IN_NV */
    {2, 258}, /* NV_ITEM_DEVICE_CONFIG (uint16_t size + 256 B data) */
    {3, 1},   /* NV_ITEM_BASIC_CLUSTER_DATA */
    {4, 9},   /* NV_ITEM_SWITCH_CLUSTER_DATA(0) */
    {9, 4},   /* NV_ITEM_RELAY_CLUSTER_DATA(0) */
    {32, 4},  /* NV_ITEM_DEVICE_TYPE */
    {33, 1},  /* NV_ITEM_MULTI_PRESS_RESET_COUNT */
    {34, 16}, /* NV_ITEM_POLL_CONTROL_CONFIG */
    {35, 1},  /* NV_ITEM_RELAY_PHYSICAL_MODE(0) */
    {40, 16}, /* NV_ITEM_MIGRATION_MARKER / legacy PM energy */
    {41, 1},  /* NV_ITEM_RELAY_BINDING_INTENT(0) */
    {44, 16}, /* legacy PM calibration */
    {46, 1},  /* NV_ITEM_SWITCH_BINDING_COMMAND_MODE(0) */
    {51, 16}, /* legacy PM overload */
    {52, 4},  /* NV_ITEM_PM_MIGRATION_ATTEMPTS */
    {53, 1},  /* NV_ITEM_LED_BRIGHTNESS */
    {54, 16}, /* future reserve 1 */
    {55, 16}, /* future reserve 2 */
    {56, 16}, /* future reserve 3 */
    {57, 16}, /* future reserve 4 */
    {64, 16}, /* NV_ITEM_ENERGY_ACCUMULATION(1) */
    {68, 16}, /* NV_ITEM_ENERGY_CALIBRATION */
    {69, 16}, /* NV_ITEM_OVERLOAD_CONFIG */
    {70, 4},  /* NV_ITEM_ROUTER_RESCUE_BUDGET */
    {71, 4},  /* NV_ITEM_RECOVERY_WEDGE_CREDIT */
    {72, 4},  /* NV_ITEM_RECOVERY_DIAGNOSTIC */
    {73, 35}, /* NV_ITEM_RELAY_SCHEDULE */
};

static void verify_all(u8 updated_id, u16 updated_len, u8 old_v, u8 new_v) {
    for (unsigned j = 0; j < sizeof(settings) / sizeof(*settings); j++) {
        assert(read_item(settings[j].id, settings[j].size) == settings[j].id);
    }
    u8 v = read_item(META_ID, META_SIZE);
    if (updated_id == META_ID) {
        assert(v == old_v || v == new_v);
    } else {
        assert(v == META_ID);
    }
    for (unsigned j = 0; j < CRIT_PAGES; j++) {
        u8 id = (u8)(CRIT_FIRST + j);
        v = read_item(id, PAGE_SIZE);
        if (id == updated_id) {
            assert(v == old_v || v == new_v);
        } else {
            assert(v == id);
        }
    }
    for (unsigned j = 0; j < TRANS_PAGES; j++) {
        u8 id = (u8)(TRANS_FIRST + j);
        v = read_item(id, PAGE_SIZE);
        if (id == updated_id) {
            assert(v == old_v || v == new_v);
        } else {
            assert(v == id);
        }
    }
    (void)updated_len;
}

static void check_no_sdk_item_id_collision(void) {
    /* Verify journal IDs 80..94 never collide with SDK nv_item_t or settings. */
    assert(NV_ITEM_APP_GP_TRANS_TABLE < META_ID);
    assert(TRANS_FIRST + TRANS_PAGES - 1 < NV_ITEM_APS_BINDING_TABLE_V2);
    assert(TRANS_FIRST + TRANS_PAGES - 1 < NV_ITEM_ID_MAX);
    for (unsigned j = 0; j < sizeof(settings) / sizeof(*settings); j++) {
        assert(settings[j].id < META_ID ||
               settings[j].id > TRANS_FIRST + TRANS_PAGES - 1);
    }
    for (u8 id = META_ID; id <= TRANS_FIRST + TRANS_PAGES - 1; id++) {
        assert(id != NV_ITEM_ID_INVALID);
        assert(id != NV_ITEM_NWK_FRAME_COUNT);
        assert(id != NV_ITEM_APS_BINDING_TABLE_V2);
    }
}

int main(void) {
    check_no_sdk_item_id_collision();
    memset(bank, 0xff, sizeof(bank));
    for (unsigned j = 0; j < sizeof(settings) / sizeof(*settings); j++) {
        write_item(settings[j].id, settings[j].size, settings[j].id);
    }
    write_item(META_ID, META_SIZE, META_ID);
    for (unsigned j = 0; j < CRIT_PAGES; j++) {
        write_item((u8)(CRIT_FIRST + j), PAGE_SIZE, (u8)(CRIT_FIRST + j));
    }
    for (unsigned j = 0; j < TRANS_PAGES; j++) {
        write_item((u8)(TRANS_FIRST + j), PAGE_SIZE, (u8)(TRANS_FIRST + j));
    }

    /* Confirm all 42 items fit inside one 4 KiB APP sector with positive free
     * margin, and trigger a real sector compaction rollover. */
    unsigned sector_changes = erases;
    u8 old = CRIT_FIRST, next = 0;
    for (unsigned i = 0; i < 64; ++i) {
        memcpy(baseline, bank, sizeof(bank));
        operations = 0;
        programmed = 0;
        next = (u8)(120 + i);
        write_item(CRIT_FIRST, PAGE_SIZE, next);
        if (erases != sector_changes) break;
        old = next;
    }
    assert(erases > sector_changes);
    unsigned io_count = operations;
    printf("APP rollover: %u ops, %u programmed bytes for %u-byte journal page (42 items)\n",
           io_count, programmed, PAGE_SIZE);

#ifdef EXPECT_UNPATCHED_FAILURE
    /* Prove that unpatched Telink SDK loses NV_MODULE_APP on the final 1-byte
     * promotion cut (0xFAFA -> 0xFA7A after oldSect became 0x5050). */
    memcpy(bank, baseline, sizeof(bank));
    operations = 0;
    cut = io_count;
    prefix_cut = 1;
    if (!setjmp(power_cut)) {
        write_item(CRIT_FIRST, PAGE_SIZE, next);
        abort();
    }
    cut = 0;
    u8 probe[PAGE_SIZE];
    assert(nv_flashReadNew(1, NV_MODULE_APP, CRIT_FIRST, PAGE_SIZE, probe) != NV_SUCC);
    return 0;
#else
    /* Exhaustive power-cut test across every flash operation x prefix cut 0..2. */
    for (unsigned stage = 1; stage <= io_count; stage++) {
        for (prefix_cut = 0; prefix_cut <= 2; prefix_cut++) {
            memcpy(bank, baseline, sizeof(bank));
            operations = 0;
            cut = stage;
            if (!setjmp(power_cut)) {
                write_item(CRIT_FIRST, PAGE_SIZE, next);
                abort();
            }
            cut = 0;
            verify_all(CRIT_FIRST, PAGE_SIZE, old, next);
            /* Further writes after recovery must succeed cleanly. */
            write_item(CRIT_FIRST, PAGE_SIZE, 0xea);
            verify_all(CRIT_FIRST, PAGE_SIZE, 0xea, 0xea);
        }
    }

    /* Explicitly test both torn promotion bit patterns (0xFA7A and 0x7AFA)
     * plus a second power cut mid-recovery inside nv_sector_read(). */
    for (unsigned pat = 0; pat < 2; pat++) {
        memcpy(bank, baseline, sizeof(bank));
        operations = 0;
        cut = io_count;
        prefix_cut = 1;
        if (!setjmp(power_cut)) {
            write_item(CRIT_FIRST, PAGE_SIZE, next);
            abort();
        }
        cut = 0;
        /* Locate the torn 0xFA7A sector header and also test 0x7AFA. */
        unsigned found = 0;
        for (unsigned s = 0; s < 2; s++) {
            u16 flag = (u16)bank[s * FLASH_SECTOR_SIZE] |
                       ((u16)bank[s * FLASH_SECTOR_SIZE + 1] << 8);
            if (flag == 0xFA7Au) {
                found++;
                if (pat == 1) {
                    bank[s * FLASH_SECTOR_SIZE] = 0xFAu;
                    bank[s * FLASH_SECTOR_SIZE + 1] = 0x7Au;
                }
            }
        }
        assert(found == 1);
        /* Cut during recovery promotion write (2nd write inside nv_sector_read),
         * then reboot again and verify full recovery. */
        operations = 0;
        cut = 2;
        prefix_cut = 1;
        if (!setjmp(power_cut)) {
            u8 dummy[PAGE_SIZE];
            (void)nv_flashReadNew(1, NV_MODULE_APP, CRIT_FIRST, PAGE_SIZE, dummy);
            abort();
        }
        cut = 0;
        verify_all(CRIT_FIRST, PAGE_SIZE, old, next);
        write_item(CRIT_FIRST, PAGE_SIZE, 0xeb);
        verify_all(CRIT_FIRST, PAGE_SIZE, 0xeb, 0xeb);
    }

    /* 7-day endurance envelope simulation:
     * 7 days * (4 crit + 2 summaries + 12 trans flushes + 4 meta + 4 energy + 4 relay). */
    erases = 0;
    for (unsigned day = 0; day < 7; day++) {
        for (unsigned w = 0; w < 6; w++) {
            u8 page = (u8)(CRIT_FIRST + ((day * 6 + w) % CRIT_PAGES));
            write_item(page, PAGE_SIZE, (u8)(0x40 + day));
        }
        for (unsigned w = 0; w < 12; w++) {
            u8 page = (u8)(TRANS_FIRST + ((day * 12 + w) % TRANS_PAGES));
            write_item(page, PAGE_SIZE, (u8)(0x80 + day));
        }
        for (unsigned w = 0; w < 4; w++) {
            write_item(META_ID, META_SIZE, (u8)(0xa0 + day));
            write_item(64, 16, (u8)(0xb0 + day));
            write_item(9, 4, (u8)(0xc0 + day));
        }
    }
    printf("7-day simulated workload: %u sector erases (%.1f/day across 2 sectors)\n",
           erases, erases / 7.0);
    /* Must stay well under 15 erases/sector/day (~18+ years at 100k cycles). */
    assert(erases <= 150);
    return 0;
#endif
}
