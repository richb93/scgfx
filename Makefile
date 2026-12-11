CC ?= gcc
CFLAGS ?= -Wall -Wextra -O2
CPPFLAGS ?= -Iinclude

SCGFX_SRC = $(wildcard src/*.c)
SCGFX_OBJ = $(SCGFX_SRC:.c=.o)

all: scgfx genscroll

$(SCGFX_OBJ): include/scgfx_internal.h include/sc8850.h

test: scgfx
	python3 tests/test_sc8850.py
	python3 tests/test_yamaha.py
	python3 tests/test_targets.py
	python3 tests/test_bounce.py

scgfx: $(SCGFX_OBJ)
	$(CC) $(CFLAGS) $(SCGFX_OBJ) -o $@

genscroll: tools/genscroll.c
	$(CC) $(CFLAGS) tools/genscroll.c -o $@

clean:
	rm -f $(SCGFX_OBJ) scgfx genscroll

distclean: clean
	rm -f *.log

.PHONY: all clean distclean test