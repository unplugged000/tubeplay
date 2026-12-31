CFLAGS ?= -O2 -Wall -Wextra
SHARED = $(CC) $(CFLAGS) -fPIC -shared -o $@.new $(filter %.c,$^)
# Allow transitive shared-library dependencies when linking with non-system toolchains.
PROGRAM = $(CC) $(CFLAGS) -Wl,--allow-shlib-undefined -o $@.new $(filter %.c,$^)
# A game that is running keeps the library it started with.
PLACE = mv $@.new $@
PROTOCOLS := $(shell pkg-config --variable=pkgdatadir wayland-protocols)
DRM := $(shell pkg-config --cflags libdrm)

LIBC32 := $(firstword $(wildcard /usr/lib/i386-linux-gnu/libc.so.6 /usr/lib32/libc.so.6 /lib/libc.so.6))
LIB32_TARGETS := $(if $(LIBC32),build/lib32/libXxf86vm.so.1)

all: build/tvwindow.so build/tvlease.so build/tvlease.json build/tvoverlay.so build/tvoverlay.json \
     build/tvborrow build/coreoptions.so build/tubeplay_test_libretro.so \
     build/tvstage build/tvframes.so build/tvframes.json build/tvapart.so $(LIB32_TARGETS)

build:
	mkdir -p build

build/tvwindow.so: native/display/tvwindow.c build/presentation-time.c build/presentation-time.h | build
	$(SHARED) -Ibuild -lwayland-client
	$(PLACE)

build/tvlease.so: native/display/tvlease.c | build
	$(SHARED) -fvisibility=hidden $(DRM) -ldrm
	$(PLACE)

build/tvborrow: native/display/tvborrow.c build/drm-lease-v1.c build/drm-lease-v1.h | build
	$(PROGRAM) -Ibuild $(DRM) -lwayland-client
	$(PLACE)

# RetroArch's stand-in for the test machine. See tools/vm/lease_check.py.
build/standin/retroarch: tools/vm/standin.c build/drm-lease-v1.c build/drm-lease-v1.h | build
	mkdir -p $(@D)
	$(PROGRAM) -Ibuild $(DRM) -lwayland-client -ldrm -ldl
	$(PLACE)

build/tvlease.json: native/display/tvlease.json | build
	cp $< $@

build/tvoverlay.so: native/display/tvoverlay.c native/display/tvoverlay.h | build
	$(SHARED) -fvisibility=hidden
	$(PLACE)

build/tvoverlay.json: native/display/tvoverlay.json | build
	cp $< $@

# The stage of a recomp, and the layer that brings it the game's pictures.
build/tvstage: native/stage/tvstage.c native/stage/tvstage.h native/stage/tvstage-shaders.h native/display/tvoverlay.h build/xdg-shell.c build/xdg-shell.h | build
	$(PROGRAM) -Ibuild -lwayland-client -lvulkan -lX11 -lXext -lXrandr -lXtst
	$(PLACE)

build/tvframes.so: native/stage/tvframes.c native/stage/tvstage.h | build
	$(SHARED) -fvisibility=hidden
	$(PLACE)

build/tvframes.json: native/stage/tvframes.json | build
	cp $< $@

build/tvapart.so: native/stage/tvapart.c | build
	$(SHARED) -ldl
	$(PLACE)

build/lib32/libXxf86vm.so.1: native/stage/tvxf86vm.c | build
	mkdir -p $(@D)
	$(CC) -m32 $(CFLAGS) -fPIC -shared -nostdlib -Wl,-soname,libXxf86vm.so.1 -o $@.new $< $(LIBC32)
	$(PLACE)

build/coreoptions.so: native/libretro/coreoptions.c native/libretro/libretro.h native/display/tvoverlay.h | build
	$(SHARED)
	$(PLACE)

build/tubeplay_test_libretro.so: native/libretro/testcore.c native/libretro/libretro.h | build
	$(SHARED)
	$(PLACE)

# Warnings and tests for the C code. This needs no TV and no desktop.
# Only here do warnings count as errors: another compiler may warn about
# something new, and that must not stop an installation.
check: all build/warnings build/test_tvlease build/test_tvoverlay build/test_tvframes \
       build/test_tvborrow build/test_tvborrow_orders build/test_coreoptions \
       build/test_tvwindow build/test_tvstage
	./build/test_tvlease
	./build/test_tvoverlay
	./build/test_tvframes
	./build/test_tvborrow
	./build/test_tvborrow_orders
	./build/test_coreoptions
	./build/test_tvwindow
	./build/test_tvstage

STRICT = -O2 -Wall -Wextra -Werror -Wshadow -Wformat=2 -Wundef -Wvla -Wstrict-prototypes \
	-Wnull-dereference -fanalyzer
# tvwindow.c reads arguments by a signature that the analyzer cannot follow.
STRICT += -Wno-analyzer-va-arg-type-mismatch -Wno-analyzer-va-list-exhausted

build/warnings: native/display/tvwindow.c native/display/tvlease.c native/display/tvoverlay.c native/display/tvoverlay.h native/display/tvborrow.c native/libretro/coreoptions.c native/libretro/testcore.c native/stage/tvstage.c native/stage/tvframes.c native/stage/tvapart.c native/stage/tvxf86vm.c native/stage/tvstage.h native/stage/tvstage-shaders.h build/drm-lease-v1.h build/presentation-time.h build/xdg-shell.h
	for file in $(filter native/%.c,$^); do $(CC) $(STRICT) -Ibuild $(DRM) -c -o $@ $$file || exit 1; done

# Not every linker looks for the libraries that our libraries need.
build/test_tvlease: tests/native/test_tvlease.c native/display/tvlease.c build/drm-lease-v1.c build/drm-lease-v1.h
	$(CC) -g -O1 -Wall -Wextra -Werror -fsanitize=address,undefined -fno-sanitize-recover=all \
		-Wl,--allow-shlib-undefined -o $@ $< build/drm-lease-v1.c -Ibuild $(DRM) -lwayland-client -ldrm -lm

build/test_tvframes: tests/native/test_tvframes.c native/stage/tvframes.c native/stage/tvstage.h
	$(CC) -g -O1 -Wall -Wextra -Werror -fsanitize=address,undefined -fno-sanitize-recover=all \
		-o $@ $< -lpthread

build/test_tvoverlay: tests/native/test_tvoverlay.c native/display/tvoverlay.c native/display/tvoverlay.h
	$(CC) -g -O1 -Wall -Wextra -Werror -fsanitize=address,undefined -fno-sanitize-recover=all \
		-o $@ $<

build/test_tvborrow build/test_tvborrow_orders: build/%: tests/native/%.c native/display/tvborrow.c build/drm-lease-v1.c build/drm-lease-v1.h
	$(CC) -g -O1 -Wall -Wextra -Werror -fsanitize=address,undefined -fno-sanitize-recover=all \
		-Wl,--allow-shlib-undefined -o $@ $< build/drm-lease-v1.c -Ibuild $(DRM) -lwayland-client

build/test_coreoptions: tests/native/test_coreoptions.c native/libretro/coreoptions.c native/libretro/libretro.h native/display/tvoverlay.h
	$(CC) -g -O1 -Wall -Wextra -Werror -fsanitize=address,undefined -fno-sanitize-recover=all \
		-DTUBEPLAY_TESTING -o $@ $<

build/test_tvwindow: tests/native/test_tvwindow.c native/display/tvwindow.c build/presentation-time.c build/presentation-time.h
	$(CC) -g -O1 -Wall -Wextra -Werror -fsanitize=address,undefined -fno-sanitize-recover=all \
		-Wl,--allow-shlib-undefined -o $@ $< build/presentation-time.c -Ibuild -lwayland-client -lpthread

build/test_tvstage: tests/native/test_tvstage.c native/stage/tvstage.c native/stage/tvstage.h native/stage/tvstage-shaders.h native/display/tvoverlay.h build/xdg-shell.c build/xdg-shell.h
	$(CC) -g -O1 -Wall -Wextra -Werror -fsanitize=address,undefined -fno-sanitize-recover=all \
		-Wl,--allow-shlib-undefined -o $@ $< build/xdg-shell.c -Ibuild -lwayland-client -lvulkan -lX11 -lXext -lXrandr -lXtst

build/presentation-time.%: XML = $(PROTOCOLS)/stable/presentation-time/presentation-time.xml
build/xdg-shell.%: XML = $(PROTOCOLS)/stable/xdg-shell/xdg-shell.xml
build/drm-lease-v1.%: XML = $(PROTOCOLS)/staging/drm-lease/drm-lease-v1.xml

build/%.h:
	mkdir -p build && wayland-scanner client-header $(XML) $@

build/%.c:
	mkdir -p build && wayland-scanner private-code $(XML) $@

# Only after a change to the stage's shaders. Needs `apt install glslang-tools`.
GLSLANG ?= glslang
shaders: native/stage/tvstage.vert native/stage/tvstage.frag
	mkdir -p build
	for kind in vert frag; do \
		$(GLSLANG) -V --quiet --vn tvstage_$$kind -o build/tvstage_$$kind.h native/stage/tvstage.$$kind || exit 1; done
	{ echo '/* Made by `make shaders` from tvstage.vert and tvstage.frag. Do not edit.'; \
	  echo ' * It is kept here so that an installation needs no shader compiler. */'; \
	  for kind in vert frag; do echo; sed -n 's/^const/static const/; /^static/,$$p' build/tvstage_$$kind.h; done; \
	} > native/stage/tvstage-shaders.h

.PHONY: all check shaders
.PRECIOUS: build/%.h build/%.c
