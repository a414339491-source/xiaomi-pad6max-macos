// SPDX-License-Identifier: BSD-2-Clause-Patent
#ifndef YUDI_FREESTANDING_STRING_H
#define YUDI_FREESTANDING_STRING_H
#include <stddef.h>
void *memcpy(void *to, const void *from, size_t n);
void *memmove(void *to, const void *from, size_t n);
void *memset(void *to, int c, size_t n);
int memcmp(const void *a, const void *b, size_t n);
#endif
