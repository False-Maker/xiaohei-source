#pragma once
#include <cstddef>
inline int mbedtls_base64_decode(unsigned char* out, size_t cap, size_t* n, const unsigned char* in, size_t len) {
    auto v = [](unsigned char c) { return c >= 'a' ? c - 71 : c >= 'A' ? c - 65 : c >= '0' ? c + 4 : c == '+' ? 62 : 63; };
    *n = 0; unsigned acc = 0; int bits = 0;
    for (size_t i = 0; i < len && in[i] != '='; i++) { acc = acc << 6 | v(in[i]); bits += 6; if (bits >= 8) { bits -= 8; if (*n >= cap) return -1; out[(*n)++] = acc >> bits; } }
    return 0;
}
