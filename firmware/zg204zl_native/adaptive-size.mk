# Candidate-only size exploration. Do not change the pinned v0156 flags.
# No driver, RF, ADC, CPU, PM, hardware timing, or flash I/O object is changed.
ifeq ($(ADAPTIVE_SIZE_PROFILE),compact)
$(OUT_PATH)/src/nc_all.o: GCC_FLAGS += -fno-inline-functions-called-once -fno-jump-tables
$(OUT_PATH)/src/app_EpCfg.o: GCC_FLAGS += -fno-inline-functions-called-once
$(OUT_PATH)/src/zcl_appCb.o: GCC_FLAGS += -fno-inline-functions-called-once
$(OUT_PATH)/src/zb_appCb.o: GCC_FLAGS += -fno-inline-functions-called-once
$(OUT_PATH)/src/app_main.o: GCC_FLAGS += -fno-inline-functions-called-once
$(OUT_PATH)/src/reporting.o: GCC_FLAGS += -fno-inline-functions-called-once
$(OUT_PATH)/src/app_utils.o: GCC_FLAGS += -Os -fno-inline-small-functions -fno-jump-tables
$(OUT_PATH)/src/zlx2lx.o: GCC_FLAGS += -Os -fno-inline-small-functions -fno-jump-tables
$(OUT_PATH)/src/custom_zcl/zcl_illuminance_level_sensing.o: GCC_FLAGS += -Os -fno-inline-small-functions -fno-jump-tables
$(OUT_PATH)/zigbee/zcl/%.o: GCC_FLAGS += -fno-inline-functions-called-once
$(OUT_PATH)/zigbee/bdb/%.o: GCC_FLAGS += -fno-inline-functions-called-once
$(OUT_PATH)/zigbee/ota/%.o: GCC_FLAGS += -fno-inline-functions-called-once
$(OUT_PATH)/zigbee/af/%.o: GCC_FLAGS += -fno-inline-functions-called-once
$(OUT_PATH)/zigbee/zdo/%.o: GCC_FLAGS += -fno-inline-functions-called-once
endif
