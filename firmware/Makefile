# xumer firmware. `make` builds the minimal and full images, `make test` runs
# the portable modules' unit tests on the host with coverage.

LUFA_PATH ?= /opt/lufa/LUFA
BUILD ?= build
GIT_COMMIT ?=
GIT_DIRTY ?= 0
PYTHON ?= python3
NM ?= avr-nm
OBJDUMP ?= avr-objdump

MCU := atmega32u2
spec = $(shell sed -n 's/^\#define $(1) //p' gen/xumer_spec.h)
CPU_HZ := $(call spec,XU_BOARD_CPU_HZ)
APP_MAX := $(call spec,XU_BOARD_APP_MAX_BYTES)
# The sniff table sits on a 256-byte boundary at the start of RAM, data after.
SNIFF_TABLE := 0x800100
DATA_START := 0x800200

PORTABLE := src/bus.c src/command.c src/control.c src/descriptors.c \
	src/engine.c src/fast.c src/guards.c src/iec.c src/identify.c
AVR_SRC := $(PORTABLE) src/hw_avr.c src/main.c src/usb_poll.c
LUFA_SRC := $(addprefix $(LUFA_PATH)/Drivers/USB/Core/, \
	AVR8/Device_AVR8.c AVR8/Endpoint_AVR8.c AVR8/EndpointStream_AVR8.c \
	AVR8/USBController_AVR8.c DeviceStandardReq.c Events.c USBTask.c)

DEFS := -DF_CPU=$(CPU_HZ)UL -DF_USB=$(CPU_HZ)UL -DARCH=ARCH_AVR8 \
	-DBOARD=BOARD_NONE -DUSE_LUFA_CONFIG_HEADER
INCS := -Isrc -Igen -I$(BUILD) -I$(LUFA_PATH)/..
AVR_CFLAGS := -mmcu=$(MCU) -Os -std=gnu11 -ffunction-sections -fdata-sections \
	-fshort-enums -fno-strict-aliasing -fcallgraph-info=su $(DEFS) $(INCS)
WARN := -Wall -Wextra -Werror
AVR_WARN := $(WARN) -Wvla -Walloca -Wstringop-overflow=3 -fanalyzer \
	-Wdangling-pointer=2 -Wuse-after-free=3 -Warray-bounds=2
AVR_LDFLAGS := -mmcu=$(MCU) -Wl,--gc-sections \
	-Wl,--defsym=__TEXT_REGION_LENGTH__=$(APP_MAX)
FULL_LDFLAGS := -Wl,--section-start=.sniff_table=$(SNIFF_TABLE) \
	-Wl,-Tdata=$(DATA_START)

objs = $(patsubst src/%.c,$(BUILD)/$(1)/%.o,$(AVR_SRC)) \
	$(patsubst $(LUFA_PATH)/%.c,$(BUILD)/$(1)/lufa/%.o,$(LUFA_SRC))
MIN_OBJ := $(call objs,minimal)
FULL_OBJ := $(call objs,full) $(BUILD)/full/timed.o $(BUILD)/full/fast_timed.o
HEADERS := Makefile $(BUILD)/buildinfo.h gen/xumer_spec.h $(wildcard src/*.h)

.DELETE_ON_ERROR:
.PHONY: all clean test sanitize portcheck
all: $(BUILD)/minimal.hex $(BUILD)/full.hex $(BUILD)/cyclecheck.txt portcheck

$(BUILD)/buildinfo.h: FORCE
	$(PYTHON) ../tools/buildinfo.py --out $@ --root .. \
		$(if $(GIT_COMMIT),--commit $(GIT_COMMIT) --dirty $(GIT_DIRTY))

$(BUILD)/minimal/lufa/%.o: $(LUFA_PATH)/%.c src/LUFAConfig.h
	@mkdir -p $(dir $@)
	avr-gcc $(AVR_CFLAGS) -DXU_IMAGE_MINIMAL -c $< -o $@

$(BUILD)/full/lufa/%.o: $(LUFA_PATH)/%.c src/LUFAConfig.h
	@mkdir -p $(dir $@)
	avr-gcc $(AVR_CFLAGS) -DXU_IMAGE_FULL -c $< -o $@

$(BUILD)/minimal/%.o: src/%.c $(HEADERS)
	@mkdir -p $(dir $@)
	avr-gcc $(AVR_CFLAGS) -DXU_IMAGE_MINIMAL $(AVR_WARN) -c $< -o $@

$(BUILD)/full/%.o: src/%.c $(HEADERS)
	@mkdir -p $(dir $@)
	avr-gcc $(AVR_CFLAGS) -DXU_IMAGE_FULL $(AVR_WARN) -c $< -o $@

$(BUILD)/full/timed.o: src/timed.S $(HEADERS)
	@mkdir -p $(dir $@)
	avr-gcc $(AVR_CFLAGS) -DXU_IMAGE_FULL -c $< -o $@

$(BUILD)/full/fast_timed.o: src/fast.S $(HEADERS)
	@mkdir -p $(dir $@)
	avr-gcc $(AVR_CFLAGS) -DXU_IMAGE_FULL -c $< -o $@

$(BUILD)/minimal.elf: $(MIN_OBJ) memory.ld
	avr-gcc $(AVR_LDFLAGS) $^ -o $@
	avr-size $@

$(BUILD)/full.elf: $(FULL_OBJ) memory.ld sniff.ld
	avr-gcc $(AVR_LDFLAGS) $(FULL_LDFLAGS) $^ -o $@
	avr-size $@

$(BUILD)/%.hex: $(BUILD)/%.elf
	avr-objcopy -O ihex -R .eeprom -R .fuse -R .lock -R .signature $< $@
	sha256sum $@

$(BUILD)/cyclecheck.txt: $(BUILD)/minimal.elf $(BUILD)/full.elf ../tools/cyclecheck.py ../spec/xumer.toml memory.toml
	$(PYTHON) ../tools/cyclecheck.py $(filter %.elf,$^) --spec ../spec/xumer.toml --stack memory.toml --report $@ \
		--nm $(NM) --objdump $(OBJDUMP)

portcheck: $(BUILD)/minimal.elf $(BUILD)/full.elf
	$(PYTHON) ../tools/portcheck.py $(BUILD)/minimal.elf --objdump $(OBJDUMP) \
		--nm $(NM)
	$(PYTHON) ../tools/portcheck.py $(BUILD)/full.elf --full \
		--objdump $(OBJDUMP) --nm $(NM)

HOST_CC ?= gcc
HOST_BUILD := build/host
HOST_CFLAGS := -std=gnu11 -g $(WARN) -I$(CURDIR)/test \
	-I$(CURDIR)/src -I$(CURDIR)/gen -DXU_IMAGE_FULL

UNIT_SRC := $(PORTABLE) $(wildcard test/*.c)
$(HOST_BUILD)/unit: UNIT_FLAGS := -O0 --coverage
$(HOST_BUILD)/sanitized: UNIT_FLAGS := -O1 -fno-omit-frame-pointer -no-pie \
	-fsanitize=address,undefined,bounds-strict -fsanitize-address-use-after-scope \
	-fno-sanitize-recover=all

$(HOST_BUILD)/unit $(HOST_BUILD)/sanitized: $(UNIT_SRC) $(wildcard test/*.h src/*.h) gen/xumer_spec.h Makefile
	@mkdir -p $(@D)
	cd $(@D) && $(HOST_CC) $(HOST_CFLAGS) $(UNIT_FLAGS) \
		$(addprefix $(CURDIR)/,$(UNIT_SRC)) -o $(@F)

sanitize: $(HOST_BUILD)/sanitized
	ASAN_OPTIONS=detect_stack_use_after_return=1 UBSAN_OPTIONS=print_stacktrace=1 $<

test: $(HOST_BUILD)/unit
	rm -f $(HOST_BUILD)/*.gcda
	$(HOST_BUILD)/unit
	cd $(HOST_BUILD) && gcovr --root $(CURDIR) --filter $(CURDIR)/src/ \
		--fail-under-line 85 --txt -

clean:
	rm -rf $(BUILD)

FORCE:

BRIDGE_SRC := $(PORTABLE) test/fake_hw.c test/bridge/engine.c

$(HOST_BUILD)/engine.so: $(BRIDGE_SRC) $(wildcard test/*.h src/*.h) gen/xumer_spec.h
	mkdir -p $(@D)
	$(HOST_CC) -std=gnu11 -O2 $(WARN) -Itest -Isrc -Igen -DXU_IMAGE_FULL \
		-shared -fPIC -Wl,-z,defs $(BRIDGE_SRC) -o $@.$$$$ && mv $@.$$$$ $@
