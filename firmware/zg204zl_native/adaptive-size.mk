# Candidate-only size exploration. Do not change the pinned v0156 flags.
# No driver, RF, ADC, CPU, PM, hardware timing, or flash I/O object is changed.
ifneq ($(filter compact aggressive combined,$(ADAPTIVE_SIZE_PROFILE)),)
$(OUT_PATH)/src/nc_all.o: GCC_FLAGS += -fno-inline-functions-called-once -fno-jump-tables
$(OUT_PATH)/src/app_EpCfg.o: GCC_FLAGS += -fno-inline-functions-called-once
$(OUT_PATH)/src/zcl_appCb.o: GCC_FLAGS += -fno-inline-functions-called-once
$(OUT_PATH)/src/zb_appCb.o: GCC_FLAGS += -fno-inline-functions-called-once
$(OUT_PATH)/src/app_main.o: GCC_FLAGS += -fno-inline-functions-called-once
$(OUT_PATH)/src/reporting.o: GCC_FLAGS += -fno-inline-functions-called-once
$(OUT_PATH)/src/patch_z_sdk/drv_nv.o: GCC_FLAGS += -fno-inline-functions-called-once
$(OUT_PATH)/proj/common/utility.o: GCC_FLAGS += -fno-inline-functions-called-once
$(OUT_PATH)/proj/common/mempool.o: GCC_FLAGS += -fno-inline-functions-called-once
$(OUT_PATH)/proj/os/ev_buffer.o: GCC_FLAGS += -fno-inline-functions-called-once
$(OUT_PATH)/src/app_utils.o: GCC_FLAGS += -Os -fno-inline-small-functions -fno-jump-tables
$(OUT_PATH)/src/custom_zcl/zcl_illuminance_level_sensing.o: GCC_FLAGS += -Os -fno-inline-small-functions -fno-jump-tables
$(OUT_PATH)/zigbee/zcl/%.o: GCC_FLAGS += -fno-inline-functions-called-once
$(OUT_PATH)/zigbee/bdb/%.o: GCC_FLAGS += -fno-inline-functions-called-once
$(OUT_PATH)/zigbee/ota/%.o: GCC_FLAGS += -fno-inline-functions-called-once
$(OUT_PATH)/zigbee/af/%.o: GCC_FLAGS += -fno-inline-functions-called-once
$(OUT_PATH)/zigbee/zdo/%.o: GCC_FLAGS += -fno-inline-functions-called-once
endif

ifneq ($(filter software combined,$(ADAPTIVE_SIZE_PROFILE)),)
$(OUT_PATH)/src/reporting.o: GCC_FLAGS += -Os -fno-inline-small-functions -fno-jump-tables
$(OUT_PATH)/src/app_utils.o: GCC_FLAGS += -Os -fno-inline-small-functions -fno-jump-tables
$(OUT_PATH)/src/zcl_appCb.o: GCC_FLAGS += -Os -fno-inline-small-functions -fno-jump-tables
$(OUT_PATH)/zigbee/af/zb_af.o: GCC_FLAGS += -Os -fno-inline-small-functions -fno-jump-tables
$(OUT_PATH)/zigbee/zdo/zdp.o: GCC_FLAGS += -Os -fno-inline-small-functions -fno-jump-tables
$(OUT_PATH)/proj/os/ev_buffer.o: GCC_FLAGS += -Os -fno-inline-small-functions -fno-jump-tables
$(OUT_PATH)/proj/common/mempool.o: GCC_FLAGS += -Os -fno-inline-small-functions -fno-jump-tables
$(OUT_PATH)/proj/common/utility.o: GCC_FLAGS += -Os -fno-inline-small-functions -fno-jump-tables
endif

# Separate, non-promoted exploration: measure full non-mandatory inlining cost.
ifeq ($(ADAPTIVE_SIZE_PROFILE),aggressive)
$(OUT_PATH)/src/nc_all.o: GCC_FLAGS += -fno-inline
$(OUT_PATH)/src/app_EpCfg.o: GCC_FLAGS += -fno-inline
$(OUT_PATH)/src/zcl_appCb.o: GCC_FLAGS += -fno-inline
$(OUT_PATH)/src/zb_appCb.o: GCC_FLAGS += -fno-inline
$(OUT_PATH)/src/reporting.o: GCC_FLAGS += -fno-inline
$(OUT_PATH)/zigbee/zcl/zcl.o: GCC_FLAGS += -fno-inline
$(OUT_PATH)/zigbee/ota/ota.o: GCC_FLAGS += -fno-inline
$(OUT_PATH)/zigbee/bdb/bdb.o: GCC_FLAGS += -fno-inline
endif
