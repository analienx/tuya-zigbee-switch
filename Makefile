# Main Makefile - delegates to target-specific Makefiles

# Default target
help:
	@echo "Tuya Zigbee Switch"
	@echo "============================================="
	@echo ""
	@echo "Quick Start:"
	@echo "  make stub/build    - Build stub device for testing/simulation"
	@echo "  make stub/run      - Run stub device interactively"
	@echo "  make tests          - Run automated tests (builds stub first)"
	@echo ""
	@echo "Telink Development:"
	@echo "  make telink/tools/all - Download and install Telink tools"
	@echo "  make telink/build     - Build firmware for Telink TC32"
	@echo "  make telink/help      - Show Telink build system help"
	@echo ""
	@echo "Silabs Development:"
	@echo "  make silabs/tools/all - Download and install Silicon Labs tools"
	@echo "  make silabs/trust     - Trust SDK signature (first time setup)"
	@echo "  make silabs/gen       - Generate project files from .slcp"
	@echo "  make silabs/build     - Build firmware for EFR32MG21"
	@echo "  make silabs/install   - Flash firmware to device"
	@echo ""
	@echo "Stub/Simulation Development:"
	@echo "  make stub/help     - Show detailed stub commands"
	@echo "  make stub/build    - Build host-native simulation binary"
	@echo "  make stub/run      - Run stub device with REPL interface"
	@echo "  make stub/clean    - Clean stub build and NVM data"
	@echo ""
	@echo "Testing:"
	@echo "  make tests          - Run full pytest suite against stub device"
	@echo ""
	@echo "Bootloader:"
	@echo "  make silabs/bootloader_build   - Build bootloader"
	@echo "  make silabs/bootloader_install - Flash bootloader"
	@echo ""
	@echo "Tools:"
	@echo "  make tools/help                    - Show all available tools commands"
	@echo "  make tools/clean_z2m_index         - Clear all Zigbee2MQTT OTA index files"
	@echo "  make tools/update_converters       - Generate Z2M converter files"
	@echo "  make tools/update_zha_quirk        - Generate ZHA quirks file"
	@echo "  make tools/update_homed_extension  - Generate HOMEd extensions file"
	@echo "  make tools/update_supported_devices - Generate supported devices documentation"
	@echo "  make tools/freeze_ota_links        - Replace branch refs with commit hashes"
	@echo "  make tools/unused_image_type       - Show next available firmware image type ID"
	@echo ""
	@echo "Device-Specific Builds:"
	@echo "  BOARD=DEVICE_NAME make board/build - Build specific device from device_db.yaml"
	@echo ""
	@echo "Bulk Operations:"
	@echo "  make_scripts/make_all.sh     - Build all devices (CI pipeline equivalent)"
	@echo ""
	@echo "Setup and Environment:"
	@echo "  make setup           - Install all tools and setup Python venv"
	@echo "  make setup_venv      - Setup Python virtual environment only"
	@echo ""
	@echo "For detailed help on specific targets:"
	@echo "  make board/help        - Show device database build system help"
	@echo "  make silabs/help       - Show Silicon Labs build system help"
	@echo "  make silabs/tools/help - Show Silicon Labs tools help"
	@echo "  make telink/help       - Show Telink build system help" 
	@echo "  make telink/tools/help - Show Telink tools help"
	@echo "  make stub/help         - Show stub device build system help"
	@echo ""

stub/%:
	$(MAKE) -C src/stub $*

silabs/%:
	$(MAKE) -C src/silabs $*

telink/%:
	$(MAKE) -C src/telink $*

tools/%:
	$(MAKE) -f tools.mk $*

board/%:
	$(MAKE) -f board.mk $*

# Pick a Python interpreter for test runs. In some environments (notably WSL
# minimal installs), `python` may be missing while `python3` exists.
PYTHON ?= $(shell command -v python >/dev/null 2>&1 && echo python || echo python3)

# Offline, build-only cross-role gate for BSEED PM shared-core firmware.
# Python venv and Telink SDK/toolchain required; no live-device operations.
bseed/pm-matrix:
	$(PYTHON) helper_scripts/bseed_pm_variant_matrix.py

# Source-only paired Router contract. Native compilation for both PM and non-PM
# remains authoritative in GitHub-hosted telink-router-ci.yml; this target checks
# release identities and shared recovery invariants without any live operation.
bseed/router-pair:
	$(PYTHON) helper_scripts/bseed_router_pair_contract.py

.PHONY: avatto/matrix
avatto/matrix:
	$(PYTHON) helper_scripts/avatto_release.py build $(AVATTO_VARIANT)

# Offline OTA identity gate: every checked-in BSEED image must match the
# released-identity registry (no relabels, monotonic versions, strings match).
bseed/identity-gate:
	$(PYTHON) helper_scripts/bseed_ota_identity.py check-index

# Print the next monotonic OTA file version for every BSEED release line.
# Release FILEVER/VERSION_STR come from emit-make-vars output, never by hand.
bseed/suggest-next:
	$(PYTHON) helper_scripts/bseed_ota_identity.py suggest-next --image-type 43556
	$(PYTHON) helper_scripts/bseed_ota_identity.py suggest-next --image-type 65024
	$(PYTHON) helper_scripts/bseed_ota_identity.py suggest-next --image-type 43555
	$(PYTHON) helper_scripts/bseed_ota_identity.py suggest-next --image-type 65026

# Run pytest tests (requires stub to be built)
tests: stub/build stub/build_end_device
	$(PYTHON) -m pytest tests/ -v

# Format all C/H files using uncrustify
format:
	find src -name '*.c' -o -name '*.h' | xargs uncrustify -c uncrustify.cfg --replace --no-backup

setup_venv:
	python3 -m venv .venv
	. .venv/bin/activate && pip install -r requirements.txt

setup: silabs/tools/all telink/tools/all setup_venv


# Define available targets for help
.PHONY: help setup setup_venv stub/% silabs/% telink/% tests tools/% board/% format bseed/pm-matrix bseed/router-pair bseed/identity-gate bseed/suggest-next
