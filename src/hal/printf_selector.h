#ifndef HAL_PRINTF_H
#define HAL_PRINTF_H

#ifdef HAL_TELINK

extern int tl_printf(const char *format, ...);

#if defined(BSEED_PM_B28WRPVX) && (!defined(UART_PRINTF_MODE) || !UART_PRINTF_MODE)
#define printf(...)    ((void)(0 ? tl_printf(__VA_ARGS__) : 0))
#else
#define printf    tl_printf
#endif

#elif defined(HAL_SILABS)

#include "stdio.h"

#else
#include <stdio.h>
#endif

#endif
