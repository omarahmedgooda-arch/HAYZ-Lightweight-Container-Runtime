CC ?= cc
CFLAGS ?= -O2 -Wall -Wextra -Werror
.PHONY: all check
all: hayz-runtime

hayz-runtime: runtime.c
	$(CC) $(CFLAGS) -std=c11 -o $@ $<

check: hayz-runtime
	bash tests/smoke.sh
