# xumer firmware. `make` builds the minimal image, `make test` runs the
# portable modules' unit tests on the host with coverage.

FW_VERSION := 0.1.0
LUFA_PATH ?= /opt/lufa/LUFA
BUILD ?= build
GIT_COMMIT ?=
GIT_DIRTY ?= 0
PYTHON ?= python3
NM ?= avr-nm

MCU := atmega32u2
CPU_HZ := $(shell sed -n 's/^\#define XU_BOARD_CPU_HZ //p' gen/xumer_spec.h)
APP_MAX := $(shell sed -n 's/^\#define XU_BOARD_APP_MAX_BYTES //p' gen/xumer_spec.h)

PORTABLE := src/command.c src/control.c src/descriptors.c src/guards.c src/identify.c
LUFA_SRC := $(addprefix $(LUFA_PATH)/Drivers/USB/Core/, \
	AVR8/Device_AVR8.c AVR8/Endpoint_AVR8.c AVR8/EndpointStream_AVR8.c \
	AVR8/USBController_AVR8.c DeviceStandardReq.c Events.c USBTask.c)

DEFS := -DF_CPU=$(CPU_HZ)UL -DF_USB=$(CPU_HZ)UL -DARCH=ARCH_AVR8 \
	-DBOARD=BOARD_NONE -DUSE_LUFA_CONFIG_HEADER -DXU_IMAGE_MINIMAL
INCS := -Isrc -Igen -I$(BUILD) -I$(LUFA_PATH)/..
AVR_CFLAGS := -mmcu=$(MCU) -Os -std=gnu11 -ffunction-sections -fdata-sections \
	-fshort-enums -fno-strict-aliasing $(DEFS) $(INCS)
WARN := -Wall -Wextra -Werror
AVR_LDFLAGS := -mmcu=$(MCU) -Wl,--gc-sections \
	-Wl,--defsym=__TEXT_REGION_LENGTH__=$(APP_MAX)

MIN_OBJ := $(patsubst src/%.c,$(BUILD)/minimal/%.o,$(PORTABLE) src/main.c src/usb_poll.c) \
	$(patsubst $(LUFA_PATH)/%.c,$(BUILD)/minimal/lufa/%.o,$(LUFA_SRC))

.PHONY: all clean test portcheck
all: $(BUILD)/minimal.hex $(BUILD)/cyclecheck.txt portcheck

$(BUILD)/buildinfo.h: FORCE
	$(PYTHON) ../tools/buildinfo.py --out $@ --version $(FW_VERSION) --root .. \
		$(if $(GIT_COMMIT),--commit $(GIT_COMMIT) --dirty $(GIT_DIRTY))

$(BUILD)/minimal/%.o: src/%.c $(BUILD)/buildinfo.h gen/xumer_spec.h $(wildcard src/*.h)
	@mkdir -p $(dir $@)
	avr-gcc $(AVR_CFLAGS) $(WARN) -c $< -o $@

$(BUILD)/minimal/lufa/%.o: $(LUFA_PATH)/%.c src/LUFAConfig.h
	@mkdir -p $(dir $@)
	avr-gcc $(AVR_CFLAGS) -c $< -o $@

$(BUILD)/minimal.elf: $(MIN_OBJ)
	avr-gcc $(AVR_LDFLAGS) $^ -o $@
	avr-size $@

$(BUILD)/minimal.hex: $(BUILD)/minimal.elf
	avr-objcopy -O ihex -R .eeprom -R .fuse -R .lock -R .signature $< $@
	sha256sum $@

$(BUILD)/cyclecheck.txt: $(BUILD)/minimal.elf
	$(PYTHON) ../tools/cyclecheck.py $< --report $@ --nm $(NM)

portcheck: $(BUILD)/minimal.elf
	$(PYTHON) ../tools/portcheck.py $< --objdump avr-objdump

HOST_CC ?= gcc
HOST_BUILD := build/host
HOST_CFLAGS := -std=gnu11 -O0 -g --coverage $(WARN) -I$(CURDIR)/test -I$(CURDIR)/src \
	-I$(CURDIR)/gen -DXU_IMAGE_MINIMAL

$(HOST_BUILD)/unit: $(PORTABLE) $(wildcard test/*.c test/*.h src/*.h) gen/xumer_spec.h
	@mkdir -p $(dir $@)
	cd $(HOST_BUILD) && $(HOST_CC) $(HOST_CFLAGS) $(addprefix $(CURDIR)/,$(PORTABLE) $(wildcard test/*.c)) -o unit

test: $(HOST_BUILD)/unit
	rm -f $(HOST_BUILD)/*.gcda
	$(HOST_BUILD)/unit
	cd $(HOST_BUILD) && gcovr --root $(CURDIR) --filter $(CURDIR)/src/ \
		--fail-under-line 85 --txt -

clean:
	rm -rf $(BUILD)

FORCE:
