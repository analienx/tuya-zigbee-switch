/* Compile the pinned SDK in this translation unit. Addresses passed as pointers
 * by its TC32 flash-copy path are flash offsets, never host pointers. */
#include "sdk.c"
#include <setjmp.h>
#include <stdio.h>

enum { BASE = 0x7a000, CAPACITY = 8192, ITEMS = 17, PAGE = 104 };
static u8 bank[CAPACITY], baseline[CAPACITY];
static unsigned operations, erases, programmed, cut, prefix_cut;
static jmp_buf power_cut;

static u8 *position(u32 addr, u32 len) {
    assert(addr >= BASE && addr <= BASE + CAPACITY && len <= BASE + CAPACITY - addr);
    return bank + addr - BASE;
}
static void flash_read(u32 addr, u32 len, u8 *dst) {
    memcpy(dst, position(addr,len), len);
}
static void flash_write(u32 addr, u32 len, u8 *src) {
    u8 *dst = position(addr,len);
    bool interrupted = ++operations == cut;
    unsigned n = interrupted ? (len * prefix_cut / 2) : len;
    for (unsigned i=0; i<n; i++) dst[i] &= src[i];
    programmed += n;
    if (interrupted) longjmp(power_cut,1);
}
static bool flash_writeWithCheck(u32 addr, u32 len, u8 *src) {
    flash_write(addr,len,src);
    return !memcmp(position(addr,len),src,len);
}
static void flash_erase(u32 addr) {
    assert(!(addr % FLASH_SECTOR_SIZE));
    bool interrupted = ++operations == cut;
    memset(position(addr,FLASH_SECTOR_SIZE),0xff,
           interrupted ? FLASH_SECTOR_SIZE * prefix_cut / 2 : FLASH_SECTOR_SIZE);
    erases++;
    if (interrupted) longjmp(power_cut,1);
}

static void write_item(u8 id, unsigned len, u8 value) {
    u8 data[160]; assert(len <= sizeof(data)); memset(data,value,len);
    assert(nv_flashWriteNew(1,NV_MODULE_APP,id,len,data)==NV_SUCC);
}
static u8 read_item(u8 id, unsigned len) {
    u8 data[160]; assert(len <= sizeof(data));
    assert(nv_flashReadNew(1,NV_MODULE_APP,id,len,data)==NV_SUCC);
    for (unsigned i=1;i<len;++i) assert(data[i]==data[0]);
    return data[0];
}

/* Conservative fixture for canonical one-relay PM settings and legacy records.
 * Occupy every historical dimmer ID as well. Reserve high IDs for logical pages. */
static const struct {u8 id,size;} settings[] = {
    {1,4},{2,130},{3,8},{4,20},{9,16},{32,4},{33,4},{34,16},{35,4},
    {40,16},{41,16},{42,16},{43,16},{44,16},{45,8},{46,8},{47,8},{48,8},
    {49,8},{50,8},{51,24},{52,4},{53,4},{64,16},{68,16},{69,24},{70,4},
    {71,4},{72,4},{73,36}
};
static void verify_items(u8 old, u8 next) {
    for (unsigned j=0;j<sizeof(settings)/sizeof(*settings);j++)
        assert(read_item(settings[j].id,settings[j].size)==settings[j].id);
    for (unsigned j=1;j<ITEMS;j++) assert(read_item(80+j,PAGE)==80+j);
    u8 current=read_item(80,PAGE);
    assert(current==old || current==next);
}

int main(void) {
    memset(bank,0xff,sizeof(bank));
    for (unsigned j=0;j<sizeof(settings)/sizeof(*settings);j++)
        write_item(settings[j].id,settings[j].size,settings[j].id);
    for (unsigned j=0;j<ITEMS;j++) write_item(80+j,PAGE,80+j);
    unsigned sector_changes=erases;
    u8 old=80, next=0;
    for (unsigned i=0; i<128; ++i) {
        memcpy(baseline,bank,sizeof(bank));
        operations=0; programmed=0; next=(u8)(100+i);
        write_item(80,PAGE,next);
        if (erases!=sector_changes) break;
        old=next;
    }
    assert(erases>sector_changes);
    unsigned io_count=operations;
    printf("APP rollover: %u flash operations, %u programmed bytes for %u payload bytes\n",
           io_count,programmed,PAGE);
    for (unsigned stage=1; stage<=io_count; stage++) {
        for (prefix_cut=0;prefix_cut<=2;prefix_cut++) {
            memcpy(bank,baseline,sizeof(bank));
            operations=0; cut=stage;
            if (!setjmp(power_cut)) { write_item(80,PAGE,next); abort(); }
            cut=0;
            verify_items(old,next);
            write_item(80,PAGE,0xea);
            verify_items(0xea,0xea);
        }
    }
    return 0;
}
