/* Constants of the image being built: kind and capability bits. */
#ifndef XU_IMAGE_H
#define XU_IMAGE_H

#include "xumer_spec.h"

#ifndef XU_IMAGE_MINIMAL
#error only the minimal image exists at this stage: build with XU_IMAGE_MINIMAL
#endif

#define XU_IMAGE_KIND XU_IMAGE_KIND_MINIMAL
#define XU_IMAGE_CAPS XU_CAPS_MINIMAL_IMAGE_MASK
#define XU_IMAGE_HAS_LINES 0

#endif
