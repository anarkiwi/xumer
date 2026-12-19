/* Constants of the image being built: kind and capability bits. */
#ifndef XU_IMAGE_H
#define XU_IMAGE_H

#include "xumer_spec.h"

#define XU_CAP(name) (1ULL << XU_CAPS_##name)

#define XU_CAPS_FULL_IMAGE_MASK                                                \
  (XU_CAP(DFU_ENTRY) | XU_CAP(ECHO) | XU_CAP(BUS_RESET) | XU_CAP(RAW) |        \
   XU_CAP(IEC) | XU_CAP(TRACE_ACTIVE) | XU_CAP(TRACE_SNIFF) |                  \
   XU_CAP(RELEASE_TIME) | XU_CAP(XB) | XU_CAP(SRQ) | XU_CAP(STREAM))

#if defined(XU_IMAGE_MINIMAL)
#define XU_IMAGE_KIND XU_IMAGE_KIND_MINIMAL
#define XU_IMAGE_CAPS XU_CAPS_MINIMAL_IMAGE_MASK
#define XU_IMAGE_HAS_LINES 0
#elif defined(XU_IMAGE_FULL)
#define XU_IMAGE_KIND XU_IMAGE_KIND_FULL
#define XU_IMAGE_CAPS XU_CAPS_FULL_IMAGE_MASK
#define XU_IMAGE_HAS_LINES 1
#else
#error build with XU_IMAGE_MINIMAL or XU_IMAGE_FULL
#endif

#endif
