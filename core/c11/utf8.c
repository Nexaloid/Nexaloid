#include "internal.h"

size_t nx_c11_utf8(const uint8_t *text, size_t length, uint32_t *scalar) {
    if (!length) return 0;
    const uint8_t lead = text[0];
    if (lead < 0x80) {
        *scalar = lead;
        return 1;
    }
    if (lead < 0xc2 || lead > 0xf4) return 0;
    const size_t width = lead < 0xe0 ? 2 : lead < 0xf0 ? 3 : 4;
    if (length < width) return 0;
    uint32_t value = lead & (0x7fu >> width);
    for (size_t i = 1; i < width; ++i) {
        if ((text[i] & 0xc0) != 0x80) return 0;
        value = (value << 6) | (text[i] & 0x3fu);
    }
    if ((width == 3 && value < 0x800) || (width == 4 && value < 0x10000) ||
        (value >= 0xd800 && value <= 0xdfff) || value > 0x10ffff)
        return 0;
    *scalar = value;
    return width;
}
