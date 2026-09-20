# Stub build configuration
HOST_CC            ?= gcc
SRC_DIR            := ..
BUILD_DIR          := ../../build/stub
BINARY             ?= $(BUILD_DIR)/stub_device
NVM_MIGRATIONS_VERSION ?= 1

CONFIG ?= X;Y;BA0u;LA1;SA2u;RA3;IA4;

# Default target
help:
	@echo "Stub Device Build System"
	@echo "========================"
	@echo ""
	@echo "Build Targets:"
	@echo "  build              - Compile the stub device binary for host testing"
	@echo ""
	@echo "Run Targets:"
	@echo "  run                - Build and run the stub device in interactive mode"
	@echo ""
	@echo "Cleanup:"
	@echo "  clean              - Remove build artifacts and NVM data"
	@echo ""
	@echo "About:"
	@echo "  The stub device provides a host-native simulation environment"
	@echo "  for testing Zigbee device functionality without hardware."
	@echo "  It includes a REPL interface and Python test integration."
	@echo ""
	@echo "Usage Example:"
	@echo "  make build         # Compile the stub device"
	@echo "  make run           # Run interactively"
	@echo ""

# Source files for stub build
SOURCES := \
	$(SRC_DIR)/app.c \
	$(SRC_DIR)/zigbee/poll_control_cluster.c \
	$(SRC_DIR)/stub/main.c \
	$(SRC_DIR)/stub/hal/gpio.c \
	$(SRC_DIR)/stub/hal/system.c \
	$(SRC_DIR)/stub/hal/timer.c \
	$(SRC_DIR)/stub/hal/tasks.c \
	$(SRC_DIR)/stub/hal/nvm.c \
	$(SRC_DIR)/stub/hal/adc.c \
	$(SRC_DIR)/stub/hal/zigbee.c \
	$(SRC_DIR)/stub/hal/ota.c \
	$(SRC_DIR)/stub/simple_repl.c \
	$(SRC_DIR)/stub/stub_app.c \
	$(SRC_DIR)/stub/commands.c \
	$(SRC_DIR)/stub/machine_io.c \
	$(SRC_DIR)/base_components/led.c \
	$(SRC_DIR)/base_components/relay.c \
	$(SRC_DIR)/base_components/button.c \
	$(SRC_DIR)/base_components/battery.c \
	$(SRC_DIR)/base_components/network_indicator.c \
	$(SRC_DIR)/base_components/overload_protection.c \
	$(SRC_DIR)/base_components/energy_measurement/hlw8012.c \
	$(SRC_DIR)/device_config/config_parser.c \
	$(SRC_DIR)/device_config/config_nv.c \
	$(SRC_DIR)/device_config/device_params_nv.c \
	$(SRC_DIR)/device_config/reset.c \
	$(SRC_DIR)/device_config/nvm_migrations.c \
	$(SRC_DIR)/device_config/device_migration.c \
	$(SRC_DIR)/device_config/pm_legacy_migration.c \
	$(SRC_DIR)/zigbee/basic_cluster.c \
	$(SRC_DIR)/zigbee/relay_cluster.c \
	$(SRC_DIR)/zigbee/switch_cluster.c \
	$(SRC_DIR)/zigbee/group_cluster.c \
	$(SRC_DIR)/zigbee/general_commands.c \
	$(SRC_DIR)/zigbee/cover_switch_cluster.c \
	$(SRC_DIR)/zigbee/cover_cluster.c \
	$(SRC_DIR)/zigbee/battery_cluster.c \
	$(SRC_DIR)/zigbee/electrical_measurement_cluster.c \
	$(SRC_DIR)/zigbee/metering_cluster.c

INCLUDES := \
	-I$(SRC_DIR) \
	-I$(SRC_DIR)/include

CFLAGS := -Wall -Wno-unused-parameter -Wno-unused-variable -g -O0 \
    -DHAL_STUB -DSTACK_BUILD=1001 -D_DEFAULT_SOURCE -DVERSION_STR="0.0.0" \
	-DNVM_MIGRATIONS_VERSION=$(NVM_MIGRATIONS_VERSION) \
	-std=c99

# Optional device-specific one-shot config migration (device_migration.c).
# MIGRATION_FROM_CONFIG enables it; the migration fires only when the stored
# config matches that string exactly and no marker is present. Values are
# taken from the environment or the command line (quote semicolons in shells).
MIGRATION_FROM_CONFIG ?=
MIGRATION_TO_CONFIG   ?=
MIGRATION_REVERT      ?=
# Exercise the exact guarded BSEED TS0726 firmware path on the host stub.
BSEED_TS0726_BOOT_TEST ?=
ifeq ($(strip $(BSEED_TS0726_BOOT_TEST)),1)
CFLAGS += -DDEVICE_CONFIG_GUARD_BSEED_TS0726_3GANG
endif

ifneq ($(strip $(MIGRATION_FROM_CONFIG)),)
CFLAGS += \
	-DDEVICE_MIGRATION_FROM_CONFIG="$(MIGRATION_FROM_CONFIG)" \
	-DDEVICE_MIGRATION_TO_CONFIG="$(MIGRATION_TO_CONFIG)"
ifeq ($(strip $(MIGRATION_REVERT)), 1)
CFLAGS += -DDEVICE_MIGRATION_REVERT
endif
endif

# Board/role flags for the same persisted-config tests used by release builds.
DEVICE_CONFIG_GUARD ?=
STUB_END_DEVICE ?=
STUB_MAINS_CLIENT ?=
ifneq ($(strip $(DEVICE_CONFIG_GUARD)),)
CFLAGS += -DDEVICE_CONFIG_GUARD_$(DEVICE_CONFIG_GUARD)
endif
ifeq ($(strip $(DEVICE_CONFIG_GUARD)),BSEED_TS011F_NONPM)
CFLAGS += -DDEFAULT_CONFIG="o1jzcxou;TS011F-BS;LC2;SB4u;RC3;ID2;M;"
endif
ifeq ($(strip $(STUB_END_DEVICE)),1)
CFLAGS += -DEND_DEVICE
endif
ifeq ($(strip $(STUB_MAINS_CLIENT)),1)
CFLAGS += -DEND_DEVICE -DBSEED_MAINS_CLIENT=1 -DDEBOUNCE_DELAY_MS=20
endif

# Dedicated unified BSEED PM target flags. Generic stub builds keep these off.
BSEED_PM_B28WRPVX ?=
BSEED_PM_B28WRPVX_PROTECTION ?=
HLW8012_VOLTAGE_MULTIPLIER ?=
HLW8012_CURRENT_MULTIPLIER ?=
HLW8012_POWER_MULTIPLIER ?=

ifeq ($(strip $(BSEED_PM_B28WRPVX)),1)
CFLAGS += -DBSEED_PM_B28WRPVX
CFLAGS += -DDEFAULT_CONFIG="b28wrpvx;TS011F-BS-PM;LC3;SB5u;RD2;IB4;M;"
SOURCES := $(filter-out $(SRC_DIR)/zigbee/cover_switch_cluster.c $(SRC_DIR)/zigbee/cover_cluster.c $(SRC_DIR)/zigbee/battery_cluster.c,$(SOURCES))
endif
ifeq ($(strip $(BSEED_PM_B28WRPVX_PROTECTION)),1)
CFLAGS += -DBSEED_PM_B28WRPVX_PROTECTION
endif
BSEED_INCIDENT_JOURNAL ?=
ifeq ($(strip $(BSEED_INCIDENT_JOURNAL)),1)
CFLAGS += -DBSEED_INCIDENT_JOURNAL
SOURCES += $(SRC_DIR)/base_components/incident_journal.c
endif
ifneq ($(strip $(HLW8012_VOLTAGE_MULTIPLIER)),)
CFLAGS += -DHLW8012_VOLTAGE_MULTIPLIER=$(HLW8012_VOLTAGE_MULTIPLIER)
endif
ifneq ($(strip $(HLW8012_CURRENT_MULTIPLIER)),)
CFLAGS += -DHLW8012_CURRENT_MULTIPLIER=$(HLW8012_CURRENT_MULTIPLIER)
endif
ifneq ($(strip $(HLW8012_POWER_MULTIPLIER)),)
CFLAGS += -DHLW8012_POWER_MULTIPLIER=$(HLW8012_POWER_MULTIPLIER)
endif

LDFLAGS := -lpthread

# Build targets
$(BUILD_DIR):
	mkdir -p $(BUILD_DIR)

build: $(BUILD_DIR)
	$(HOST_CC) $(CFLAGS) $(INCLUDES) $(SOURCES) -o $(BINARY) $(LDFLAGS)
	@echo "Stub binary built: $(BINARY)"

build_end_device: $(BUILD_DIR)
	$(HOST_CC) $(CFLAGS) -DEND_DEVICE $(INCLUDES) $(SOURCES) -o $(BUILD_DIR)/stub_end_device $(LDFLAGS)
	@echo "End device stub binary built: $(BUILD_DIR)/stub_end_device"

run: build
	./$(BINARY) --device-config "$(CONFIG)"

clean:
	rm -rf $(BUILD_DIR)
	rm -rf ../../stub_nvm_data

.PHONY: help build run test clean
