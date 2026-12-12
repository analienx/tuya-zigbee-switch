#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef int16_t s16;
typedef int32_t s32;
#define TRUE 1
#define FALSE 0
#define _attribute_packed_ __attribute__((packed))
#define OFFSETOF offsetof
#define min2(a,b) ((a)<(b)?(a):(b))
#define ZB_EXCEPTION_POST(code) abort()
#define ev_buf_allocate malloc
#define ev_buf_free free
#define foreach(i,n) for (unsigned i=0; i<(n); ++i)
#include "drv_nv.h"
static void flash_read(u32 address, u32 size, u8 *dst);
static void flash_write(u32 address, u32 size, u8 *src);
static bool flash_writeWithCheck(u32 address, u32 size, u8 *src);
static void flash_erase(u32 address);
static u32 xcrc32(u8 *src, u32 size, u32 crc) {
    while (size--) {
        crc ^= *src++;
        for (unsigned bit=0; bit<8; ++bit)
            crc = (crc >> 1) ^ ((0u - (crc & 1u)) & 0xedb88320u);
    }
    return crc;
}
