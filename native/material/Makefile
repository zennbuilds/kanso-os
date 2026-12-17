BUILD ?= $(if $(XDG_CACHE_HOME),$(XDG_CACHE_HOME),$(HOME)/.cache)/native-material-build
CXX = g++
CC = gcc
CPPFLAGS += -I$(BUILD)
CXXFLAGS += -std=c++23 -O2 -g -Wall -Wextra -fPIC -fno-gnu-unique
HYPR_FLAGS := $(shell pkg-config --cflags hyprland)
HYPR_LIBS := $(shell pkg-config --libs hyprland) -lGLESv2
HYPR_VERSION_HEADER := $(firstword $(wildcard $(addsuffix /src/version.h,$(patsubst -I%,%,$(shell pkg-config --cflags-only-I hyprland)))))
GTK_FLAGS := $(shell pkg-config --cflags gtk4 gtk4-layer-shell-0 wayland-client)
GTK_LIBS := $(shell pkg-config --libs gtk4 gtk4-layer-shell-0 wayland-client)

.PHONY: all check
all: $(BUILD)/native-material.so $(BUILD)/material-demo $(BUILD)/libnative-material-client.so $(BUILD)/protocol-test $(BUILD)/descriptor-test $(BUILD)/damage-test
	python3 control.py receipt --build-dir $(BUILD)
$(BUILD):
	mkdir -p $@
$(BUILD)/protocol.c: protocol/native-material-v1.xml | $(BUILD)
	wayland-scanner private-code $< $@
$(BUILD)/server.h: protocol/native-material-v1.xml | $(BUILD)
	wayland-scanner server-header $< $@
$(BUILD)/client.h: protocol/native-material-v1.xml | $(BUILD)
	wayland-scanner client-header $< $@
$(BUILD)/commit-client.h: | $(BUILD)
	wayland-scanner client-header $(shell pkg-config --variable=pkgdatadir wayland-protocols)/staging/commit-timing/commit-timing-v1.xml $@
$(BUILD)/commit-protocol.c: | $(BUILD)
	wayland-scanner private-code $(shell pkg-config --variable=pkgdatadir wayland-protocols)/staging/commit-timing/commit-timing-v1.xml $@
$(BUILD)/commit-protocol.o: $(BUILD)/commit-protocol.c
	$(CC) -fPIC -c $< -o $@
$(BUILD)/protocol-test: tests/protocol.c $(BUILD)/client.h $(BUILD)/commit-client.h $(BUILD)/protocol.o $(BUILD)/commit-protocol.o
	$(CC) -std=c17 -O2 -g -Wall -Wextra $(CPPFLAGS) $< $(BUILD)/protocol.o $(BUILD)/commit-protocol.o -lwayland-client -o $@
$(BUILD)/protocol.o: $(BUILD)/protocol.c
	$(CC) -fPIC -c $< -o $@
$(BUILD)/native-material.so: plugin.cpp layer-motion.hpp motion.hpp glass.hpp contrast.hpp damage.hpp descriptor.hpp compatibility.hpp $(HYPR_VERSION_HEADER) $(BUILD)/server.h $(BUILD)/protocol.o
	$(CXX) $(CPPFLAGS) $(CXXFLAGS) $(HYPR_FLAGS) -shared plugin.cpp $(BUILD)/protocol.o $(HYPR_LIBS) -o $@.tmp
	mv $@.tmp $@
$(BUILD)/material-demo: demo.c $(BUILD)/client.h $(BUILD)/protocol.o
	$(CC) -std=c17 -O2 -g -Wall -Wextra $(CPPFLAGS) $(GTK_FLAGS) demo.c $(BUILD)/protocol.o $(GTK_LIBS) -lm -o $@.tmp
	mv $@.tmp $@
$(BUILD)/libnative-material-client.so: gtk-client.c $(BUILD)/client.h $(BUILD)/protocol.o
	$(CC) -std=c17 -O2 -g -Wall -Wextra -fPIC -shared $(CPPFLAGS) $(GTK_FLAGS) gtk-client.c $(BUILD)/protocol.o $(GTK_LIBS) -o $@.tmp
	mv $@.tmp $@
$(BUILD)/descriptor-test: tests/descriptor.cpp descriptor.hpp compatibility.hpp contrast.hpp motion.hpp | $(BUILD)
	$(CXX) $(CXXFLAGS) $< -o $@
$(BUILD)/damage-test: tests/damage.cpp damage.hpp | $(BUILD)
	$(CXX) $(CXXFLAGS) $(shell pkg-config --cflags hyprutils pixman-1) $< $(shell pkg-config --libs hyprutils pixman-1) -o $@
check: $(BUILD)/descriptor-test $(BUILD)/damage-test
	$(BUILD)/descriptor-test
	$(BUILD)/damage-test
