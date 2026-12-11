#include "scgfx_internal.h"
#include <errno.h>
#include <limits.h>

/* Full-screen protocol inferred from midi-movie-player and tested in 88emu:
 * F0 41 dev 45 12 20 band 00 [108 bytes] checksum F7.
 * Six horizontal pixels per byte, MSB first in bits 5..0. Each row is
 * independently padded to 27 bytes. Band 0F commits the buffered display.
 */

static int token(FILE *f, char *s, size_t cap) {
    int c;
    size_t n = 0;
    do {
        c = fgetc(f);
        if (c == '#') while (c != EOF && c != '\n') c = fgetc(f);
    } while (c != EOF && isspace((unsigned char)c));
    if (c == EOF) return 0;
    while (c != EOF && !isspace((unsigned char)c)) {
        if (n + 1 >= cap) return 0;
        s[n++] = (char)c;
        c = fgetc(f);
    }
    /* Accept CRLF headers without swallowing any binary raster whitespace. */
    if (c == '\r') {
        c = fgetc(f);
        if (c != '\n' && c != EOF) ungetc(c, f);
    }
    s[n] = 0;
    return n != 0;
}

static int load_pixels(const char *path, uint8_t pixels[64][160]) {
    FILE *f = fopen(path, "rb");
    char tok[32];
    int ok = 0, a, b;
    if (!f) { perror(path); return 0; }
    a = fgetc(f); b = fgetc(f); rewind(f);
    if (a == 'P' && (b == '1' || b == '4')) {
        if (!token(f, tok, sizeof(tok)) ||
            strcmp(tok, b == '1' ? "P1" : "P4") ||
            !token(f, tok, sizeof(tok)) || strcmp(tok, "160") ||
            !token(f, tok, sizeof(tok)) || strcmp(tok, "64")) goto done;
        for (int y = 0; y < 64; y++) {
            if (b == '4') {
                uint8_t row[20];
                if (fread(row, 1, sizeof(row), f) != sizeof(row)) goto done;
                for (int x = 0; x < 160; x++)
                    pixels[y][x] = (row[x / 8] >> (7 - x % 8)) & 1;
            } else {
                /* P1 permits adjacent 0/1 digits as well as whitespace. */
                for (int x = 0; x < 160; x++) {
                    int c;
                    do {
                        c = fgetc(f);
                        if (c == '#') while (c != EOF && c != '\n') c = fgetc(f);
                    } while (c != EOF && isspace((unsigned char)c));
                    if (c != '0' && c != '1') goto done;
                    pixels[y][x] = (uint8_t)(c - '0');
                }
            }
        }
    } else {
        char line[164];
        for (int y = 0; y < 64; y++) {
            if (!fgets(line, sizeof(line), f) || strcspn(line, "\r\n") != 160) goto done;
            for (int x = 0; x < 160; x++) {
                if (line[x] != '#' && line[x] != '.') goto done;
                pixels[y][x] = line[x] == '#';
            }
        }
    }
    ok = 1;
done:
    fclose(f);
    if (!ok) fprintf(stderr, "%s: expected a complete 160x64 PBM (P1/P4) or #/. text image\n", path);
    return ok;
}

static Sc8850Frame *queue_item(Sc8850Frames *frames, uint32_t tick, uint32_t order) {
    if (frames->count == frames->cap) {
        size_t cap = frames->cap ? frames->cap * 2 : 32;
        if (cap > SIZE_MAX / sizeof(Sc8850Frame)) return NULL;
        Sc8850Frame *items = realloc(frames->items, cap * sizeof(*items));
        if (!items) return NULL;
        frames->items = items; frames->cap = cap;
    }
    Sc8850Frame *frame = &frames->items[frames->count++];
    memset(frame, 0, sizeof(*frame)); frame->tick = tick; frame->order = order;
    return frame;
}

int sc8850_queue_event(Sc8850Frames *frames, const MidiEvent *event) {
    if (event->len > SC8850_FRAME_BYTES) return 0;
    Sc8850Frame *frame = queue_item(frames, event->tick, event->order);
    if (!frame) return 0;
    frame->event_len = event->len; memcpy(frame->fb, event->data, event->len);
    return 1;
}

int sc8850_queue_image(Sc8850Frames *frames, const char *path,
                      uint32_t tick, uint32_t order) {
    /* Read dimensions only to choose a decoder. Each decoder validates the
     * complete image, so malformed/other sizes are never silently resized. */
    FILE *f = fopen(path, "rb");
    if (!f) { perror(path); return 0; }
    int a = fgetc(f), b = fgetc(f); rewind(f);
    int legacy = 0;
    if (a == 'P' && (b == '1' || b == '4')) {
        char magic[32], w[32], h[32];
        if (token(f, magic, sizeof(magic)) && token(f, w, sizeof(w)) && token(f, h, sizeof(h)))
            legacy = !strcmp(w, "16") && !strcmp(h, "16");
    } else {
        char line[164];
        if (fgets(line, sizeof(line), f)) legacy = strcspn(line, "\r\n") == 16;
    }
    fclose(f);
    if (legacy) {
        uint8_t pixels[16][16], fb[64]; uint32_t len;
        if (!load_frame(path, pixels)) return 0;
        build_framebuffer(pixels, fb);
        uint8_t *data = make_sc55_event_data(fb, &len);
        if (!data) return 0;
        MidiEvent event = {0}; event.tick = tick; event.order = order; event.data = data; event.len = len;
        int ok = sc8850_queue_event(frames, &event); free(data); return ok;
    }
    uint8_t pixels[64][160];
    if (!load_pixels(path, pixels)) return 0;
    Sc8850Frame *frame = queue_item(frames, tick, order);
    if (!frame) return 0;
    for (int y = 0; y < 64; y++)
        for (int x = 0; x < 160; x++)
            frame->fb[y * 27 + x / 6] |= pixels[y][x] << (5 - x % 6);
    return 1;
}

typedef struct { uint32_t tick, tempo; long double us; } Tempo;
typedef struct { Tempo *items; size_t count; uint16_t division; } Clock;
typedef struct { long double start, end; } Busy;

static long double tick_us(const Clock *c, uint32_t tick) {
    size_t lo = 0, hi = c->count;
    while (lo + 1 < hi) {
        size_t mid = (lo + hi) / 2;
        if (c->items[mid].tick <= tick) lo = mid; else hi = mid;
    }
    const Tempo *t = &c->items[lo];
    return t->us + (long double)(tick - t->tick) * t->tempo / c->division;
}

static int us_tick(const Clock *c, long double us, uint32_t *tick) {
    size_t lo = 0, hi = c->count;
    while (lo + 1 < hi) {
        size_t mid = (lo + hi) / 2;
        if (c->items[mid].us <= us) lo = mid; else hi = mid;
    }
    const Tempo *t = &c->items[lo];
    long double v = t->tick + (us - t->us) * c->division / t->tempo;
    if (v < 0 || v > 0x0ffffffeu) {
        fprintf(stderr, "SC-8850 timeline exceeds supported MIDI tick range\n");
        return 0;
    }
    *tick = (uint32_t)v;
    if (tick_us(c, *tick) + 0.00001L < us) (*tick)++;
    return 1;
}

/* Input events must already be sorted. Honour real tempo changes, not 120 BPM
 * assumptions, when reserving MIDI bandwidth or converting requested FPS. */
static int clock_init(Clock *c, const EventList *events, uint16_t division) {
    memset(c, 0, sizeof(*c));
    if (!division || (division & 0x8000)) {
        fprintf(stderr, "SC-8850 mode requires PPQN timing (SMPTE is not supported)\n");
        return 0;
    }
    c->division = division;
    c->items = calloc(events->count + 1, sizeof(Tempo));
    if (!c->items) return 0;
    c->count = 1; c->items[0].tempo = 500000;
    for (size_t i = 0; i < events->count; i++) {
        const MidiEvent *e = &events->events[i];
        if (e->len == 6 && e->data[0] == 255 && e->data[1] == 0x51 && e->data[2] == 3) {
            uint32_t tempo = ((uint32_t)e->data[3] << 16) | (e->data[4] << 8) | e->data[5];
            if (!tempo) { free(c->items); c->items = NULL; return 0; }
            long double us = tick_us(c, e->tick);
            c->items[c->count++] = (Tempo){e->tick, tempo, us};
        }
    }
    return 1;
}

int sc8850_animation_tick(EventList *events, uint16_t division, uint32_t start,
                          uint64_t index, int fps, uint32_t *tick) {
    Clock c;
    qsort(events->events, events->count, sizeof(MidiEvent), compare_events);
    if (fps <= 0 || !clock_init(&c, events, division)) return 0;
    int ok = us_tick(&c, tick_us(&c, start) + (long double)index * 1000000 / fps, tick);
    free(c.items);
    return ok;
}

static uint32_t wire_bytes(const MidiEvent *e) {
    if (!e->len || e->data[0] == 255) return 0;
    if (e->data[0] == 240 || e->data[0] == 247) {
        size_t pos = 1; uint32_t len;
        if (!read_varlen_from_buf(e->data, e->len, &pos, &len)) return 0;
        return len + (e->data[0] == 240);
    }
    return e->len; /* Explicit status, conservatively ignoring running status. */
}

static int compare_frames(const void *a, const void *b) {
    const Sc8850Frame *x = a, *y = b;
    if (x->tick != y->tick) return x->tick < y->tick ? -1 : 1;
    if (x->order != y->order) return x->order < y->order ? -1 : 1;
    return 0;
}

int sc8850_schedule(Sc8850Frames *frames, EventList *events,
                   uint16_t division, int device_id, int full) {
    Clock clock;
    Busy *busy = NULL;
    size_t busy_count = 0, busy_pos = 0, packets = 0, identical = 0, delayed = 0, total_bytes = 0;
    uint8_t previous[SC8850_FRAME_BYTES] = {0};
    long double available = 0, last_frame_start = 0;
    uint32_t end_tick = 0;
    int have_previous = 0, ok = 0;
    qsort(events->events, events->count, sizeof(MidiEvent), compare_events);
    qsort(frames->items, frames->count, sizeof(Sc8850Frame), compare_frames);
    if (!clock_init(&clock, events, division)) return 0;
    busy = calloc(events->count + 1, sizeof(*busy));
    if (!busy) goto done;
    for (size_t i = 0; i < events->count; i++) {
        const MidiEvent *event = &events->events[i];
        if (event->len > 1 && event->data[0] == 240) {
            size_t p = 1; uint32_t n;
            if (read_varlen_from_buf(event->data, event->len, &p, &n) &&
                n >= 4 && n <= event->len - p && event->data[p] == 0x41 &&
                event->data[p + 2] == 0x45) {
                fprintf(stderr, "Input already contains Roland display SysEx; remove it before adding SC-8850 graphics\n");
                goto done;
            }
        }
        uint32_t bytes = wire_bytes(event);
        if (!bytes) continue;
        long double start = tick_us(&clock, events->events[i].tick);
        if (busy_count && start < busy[busy_count - 1].end) start = busy[busy_count - 1].end;
        busy[busy_count++] = (Busy){start, start + (long double)bytes * 320};
    }
    for (size_t f = 0; f < frames->count; f++) {
        const Sc8850Frame *frame = &frames->items[f];
        int bands[16], count = 0;
        int legacy = frame->event_len != 0;
        if (!legacy && have_previous && !full && !memcmp(previous, frame->fb, sizeof(previous))) {
            identical++;
            /* Retain trailing still-image duration without another SysEx. */
            long double hold = tick_us(&clock, frame->tick);
            if (hold < available) hold = available;
            if (!us_tick(&clock, hold, &end_tick)) goto done;
            continue;
        }
        if (!legacy) {
            for (int band = 0; band < 15; band++)
                if (!have_previous || full || memcmp(previous + band * 108, frame->fb + band * 108, 108))
                    bands[count++] = band;
            bands[count++] = 15;
        } else count = 1; /* Always last; current pixels, never a blank trigger. */
        long double desired = tick_us(&clock, frame->tick);
        long double start = desired > available ? desired : available;
        long double first_start = start;
        for (int b = 0; b < count; b++) {
            uint32_t tick;
            MidiEvent raw = {0}; raw.data = (uint8_t *)frame->fb; raw.len = frame->event_len;
            uint32_t bytes = legacy ? wire_bytes(&raw) : SC8850_WIRE_BYTES;
            long double slot_us = legacy ? bytes * 320.L + 1240 : SC8850_PACKET_US;
            /* Find a slot for the complete packet. Never split a SysEx around
             * a music event, move a music event, or trust USB's faster delivery. */
            for (;;) {
                if (!us_tick(&clock, start, &tick)) goto done;
                start = tick_us(&clock, tick);
                while (busy_pos < busy_count && busy[busy_pos].end <= start) busy_pos++;
                if (busy_pos == busy_count || start + slot_us <= busy[busy_pos].start) break;
                start = busy[busy_pos++].end;
            }
            if (b == 0) first_start = start;
            uint32_t len;
            uint8_t *ev;
            if (legacy) {
                len = frame->event_len; ev = malloc(len);
                if (ev) memcpy(ev, frame->fb, len);
            } else ev = make_dt1_event_data_addr(0x20, (uint8_t)bands[b], 0,
                                                   frame->fb + bands[b] * 108, 108, &len);
            if (!ev) goto done;
            ev[3] = (uint8_t)device_id; /* F0, one-byte SMF length, 41, dev. */
            if (!eventlist_add_take(events, tick, ev, len, 2000000000u + (uint32_t)packets)) {
                free(ev); goto done;
            }
            packets++; total_bytes += bytes;
            start += b + 1 < count ? slot_us : bytes * 320.L;
        }
        trace_printf("SC8850 frame=%zu requested_tick=%u bands=%d start_us=%.3Lf end_us=%.3Lf\n",
                     f + 1, frame->tick, count, first_start, start);
        if (first_start > desired + 1000) delayed++;
        last_frame_start = first_start;
        available = start;
        if (!us_tick(&clock, available, &end_tick)) goto done;
        if (!legacy) { memcpy(previous, frame->fb, sizeof(previous)); have_previous = 1; }
        else if (frame->event_len > 8 && frame->fb[6] == 0x10 && frame->fb[7] == 1)
            have_previous = 0; /* A later full-screen image must be displayed again. */
    }
    if (frames->count) {
        const uint8_t marker[] = {255, 6, 0};
        if (!eventlist_add_copy(events, end_tick, marker, sizeof(marker), UINT32_MAX)) goto done;
    }
    printf("SC-8850: %zu display updates, %zu unchanged, %zu packets (%zu wire bytes)\n",
           frames->count, identical, packets, total_bytes);
    printf("Packet spacing: 39 ms within frames, at least 37.76 ms between frames; band 0F commits.\n");
    if (delayed)
        printf("Bandwidth scheduling delayed %zu frame(s); all frames retained, music ticks unchanged.\n", delayed);
    if (g_verbose) printf("Last changed frame starts at %.3Lf s; transfer completes at %.3Lf s.\n",
                          last_frame_start / 1000000, available / 1000000);
    ok = 1;
done:
    free(busy); free(clock.items);
    return ok;
}

static int integer(const char *s, int min, int max, int *out) {
    char *end; long n;
    errno = 0; n = strtol(s, &end, 10);
    if (errno || !*s || *end || n < min || n > max) return 0;
    *out = (int)n; return 1;
}

static int load_music(const uint8_t *data, size_t size, EventList *events,
                      uint16_t *division, int interleave) {
    if (size < 14 || memcmp(data, "MThd", 4)) return 0;
    uint32_t header = read_be32(data + 4);
    unsigned format = read_be16(data + 8), tracks = read_be16(data + 10);
    if (header < 6 || (size_t)header > size - 8 || format > 1 || !tracks ||
        (format == 0 && tracks != 1) || (interleave && format != 0)) return 0;
    *division = read_be16(data + 12);
    size_t pos = (size_t)header + 8;
    uint32_t tail = 0;
    for (unsigned t = 0; t < tracks; t++) {
        if (size - pos < 8 || memcmp(data + pos, "MTrk", 4)) return 0;
        uint32_t len = read_be32(data + pos + 4), end;
        if (len > size - pos - 8 ||
            !parse_format0_track_events(data + pos + 8, len, events, &end)) return 0;
        if (end > tail) tail = end;
        pos += 8 + len;
    }
    for (size_t i = 0; i < events->count; i++) events->events[i].order = (uint32_t)i;
    const uint8_t marker[] = {255, 6, 0};
    return eventlist_add_copy(events, tail, marker, sizeof(marker), (uint32_t)events->count);
}

/* Write only generated events as a new track; source tracks are copied intact. */
static int write_merged(const char *path, const uint8_t *source, size_t source_size,
                        EventList *events) {
    FILE *f = fopen(path, "wb");
    uint16_t division;
    if (!f) { perror(path); return 0; }
    if (!copy_existing_midi_as_type1(f, source, source_size, &division)) { fclose(f); return 0; }
    qsort(events->events, events->count, sizeof(MidiEvent), compare_events);
    fwrite("MTrk", 1, 4, f); long pos = ftell(f); write_be32(f, 0); long start = ftell(f);
    uint32_t tick = 0;
    for (size_t i = 0; i < events->count; i++) {
        MidiEvent *e = &events->events[i];
        write_varlen(f, e->tick - tick); fwrite(e->data, 1, e->len, f); tick = e->tick;
    }
    fwrite("\0\xff\x2f\0", 1, 4, f);
    long end = ftell(f);
    int ok = !ferror(f) && end >= start && fseek(f, pos, SEEK_SET) == 0;
    if (ok) write_be32(f, (uint32_t)(end - start));
    ok = ok && !ferror(f);
    if (fclose(f)) ok = 0;
    return ok;
}

int sc8850_encode(int argc, char **argv) {
    const char *input = NULL, *output = NULL;
    int fps = 10, full = 0, device = 16, interleave = 0, arg = 2, ok = 0;
    EventList events = {0}; Sc8850Frames frames = {0};
    uint8_t *source = NULL; size_t source_size = 0, music_count = 0;
    uint16_t division = 24000;
    while (arg < argc && argv[arg][0] == '-') {
        const char *opt = argv[arg++];
        if (!strcmp(opt, "-delta")) full = 0;
        else if (!strcmp(opt, "-full")) full = 1;
        else if (!strcmp(opt, "-interleave")) interleave = 1;
        else if (!strcmp(opt, "-v") || !strcmp(opt, "-verbose")) g_verbose = 1;
        else if (!strcmp(opt, "-vv")) g_verbose = 2;
        else {
            if (arg == argc) { fprintf(stderr, "Missing value for %s\n", opt); goto done; }
            const char *value = argv[arg++];
            if (!strcmp(opt, "-target")) {
                if (strcmp(value, "sc8850")) goto usage_error;
            } else if (!strcmp(opt, "-fps")) {
                if (!integer(value, 1, 1000, &fps)) goto usage_error;
            } else if (!strcmp(opt, "-device")) {
                if (!integer(value, 1, 32, &device)) goto usage_error;
                device--;
            } else if (!strcmp(opt, "-o")) output = value;
            else if (!strcmp(opt, "-m")) input = value;
            else goto usage_error;
        }
    }
    if (!output || arg == argc || (interleave && !input)) goto usage_error;
    if (g_verbose >= 2) g_trace_log = open_auto_log(output);
    if (input) {
        if (!read_file(input, &source, &source_size) ||
            !load_music(source, source_size, &events, &division, interleave)) {
            fprintf(stderr, "Invalid input MIDI (Format 0/1 required; -interleave requires Format 0)\n");
            goto done;
        }
    } else {
        const uint8_t tempo[] = {255, 0x51, 3, 7, 0xa1, 0x20};
        if (!eventlist_add_copy(&events, 0, tempo, sizeof(tempo), 0)) goto done;
    }
    qsort(events.events, events.count, sizeof(MidiEvent), compare_events);
    music_count = events.count;
    Clock clock;
    if (!clock_init(&clock, &events, division)) goto done;
    for (int i = arg; i < argc; i++) {
        uint32_t tick;
        /* Initial upload is outside the animation FPS budget. Subsequent
         * source-frame times start after the first 16 packets can finish. */
        long double us = i == arg ? 0 : (frames.items[0].event_len ? 74.L * 320 : 16.L * SC8850_PACKET_US) +
                              (long double)(i - arg) * 1000000 / fps;
        if (!us_tick(&clock, us, &tick) ||
            !sc8850_queue_image(&frames, argv[i], tick, (uint32_t)(i - arg))) {
            free(clock.items); goto done;
        }
    }
    free(clock.items);
    if (!sc8850_schedule(&frames, &events, division, device, full)) goto done;
    if (input && !interleave) {
        /* schedule() sorts only the original events before appending packets. */
        EventList generated = {events.events + music_count, events.count - music_count, 0};
        ok = write_merged(output, source, source_size, &generated);
    } else ok = write_format0_from_events(output, &events, division);
    if (ok) printf("Generated %s (SC-8850 mixed-size images, requested %d fps, device %d)\n", output, fps, device + 1);
    goto done;
usage_error:
    fprintf(stderr, "Usage: scgfx encode -target sc8850 [-fps 1..1000] [-full|-delta]\n"
                    "       [-device 1..32] [-m input.mid] [-interleave] -o out.mid frame.pbm ...\n");
done:
    free(frames.items); free(source); eventlist_free(&events);
    if (g_trace_log) { fclose(g_trace_log); g_trace_log = NULL; }
    return ok ? 0 : 1;
}

int sc8850_has_writes(const GfxWriteList *writes) {
    for (size_t i = 0; i < writes->count; i++) if (writes->items[i].kind == 2) return 1;
    return 0;
}

static int output8850(const char *dir, int ascii, unsigned number, const uint8_t *fb) {
    char path[2048];
    snprintf(path, sizeof(path), "%s/frame%04u.%s", dir, number, ascii ? "txt" : "pbm");
    FILE *f = fopen(path, "w");
    if (!f) { perror(path); return 0; }
    if (!ascii) fprintf(f, "P1\n160 64\n");
    for (int y = 0; y < 64; y++) {
        for (int x = 0; x < 160; x++) {
            int bit = (fb[y * 27 + x / 6] >> (5 - x % 6)) & 1;
            if (ascii) fputc(bit ? '#' : '.', f); else fprintf(f, "%d ", bit);
        }
        fputc('\n', f);
    }
    int ok = !ferror(f);
    if (fclose(f)) ok = 0;
    return ok;
}

int sc8850_decode(const GfxWriteList *writes, const char *dir, int ascii, uint32_t grid) {
    uint8_t pending[SC8850_FRAME_BYTES] = {0}, visible[SC8850_FRAME_BYTES] = {0};
    unsigned frames = 0; uint64_t sample = 0; int have_visible = 0;
    for (size_t i = 0; i < writes->count; i++) {
        const GfxWrite *w = &writes->items[i];
        if (w->kind != 2) continue;
        /* Sample the visible, not pending, image before the next commit. */
        if (grid && have_visible && w->offset == 15) {
            while (sample < w->tick) {
                if (!output8850(dir, ascii, ++frames, visible)) return 1;
                sample += grid;
            }
        }
        memcpy(pending + w->offset * 108, w->data, 108);
        if (w->offset != 15) continue;
        memcpy(visible, pending, sizeof(visible));
        if (!have_visible) sample = w->tick;
        have_visible = 1;
        if (!grid && !output8850(dir, ascii, ++frames, visible)) return 1;
    }
    if (grid && have_visible && !output8850(dir, ascii, ++frames, visible)) return 1;
    printf("Decoded %u SC-8850 160x64 frame(s) into folder: %s\n", frames, dir);
    printf("Only band 0F commits are visible; unfinished band writes are not exported.\n");
    return frames ? 0 : 1;
}

void sc8850_analyse(const GfxWriteList *writes) {
    size_t bands = 0, commits = 0, pending = 0;
    uint32_t first = 0, last = 0;
    for (size_t i = 0; i < writes->count; i++) {
        const GfxWrite *w = &writes->items[i];
        if (w->kind != 2) continue;
        bands++; pending++;
        if (w->offset == 15) {
            if (!commits) first = w->tick;
            last = w->tick; commits++; pending = 0;
        }
    }
    printf("SC-8850 full-screen graphics (160x64):\n"
           "  Band packets: %zu (%zu wire bytes)\n"
           "  Visible refreshes (band 0F): %zu\n"
           "  First/last refresh tick: %u / %u\n"
           "  Uncommitted trailing band writes: %zu\n",
           bands, bands * (size_t)SC8850_WIRE_BYTES, commits, first, last, pending);
}

/* Compile-mode keepalives. Scan the scheduled stream, reconstructing legacy
 * delta images; never commit an SC-8850 staging buffer between band writes.
 * Insert only into wire-time gaps, without moving music or display commands. */
int display_hold_events(EventList *events, uint16_t division) {
    Clock clock;
    qsort(events->events, events->count, sizeof(MidiEvent), compare_events);
    if (!clock_init(&clock, events, division)) return 0;
    size_t original_count = events->count;
    uint8_t refresh[128], fb[64] = {0}, known[64] = {0};
    uint32_t refresh_len = 0;
    /* Shared safety margin below the roughly two-second 16x16 timeout. */
    const long double bitmap16_hold_us = 1500000;
    long double deadline = 0, busy_end = 0, interval = bitmap16_hold_us;
    int pending = 0, active = 0, ok = 0;
    for (size_t i = 0; i < original_count; i++) {
        /* Appending may relocate the event array. Its owned data stays valid. */
        MidiEvent e = events->events[i];
        long double now = tick_us(&clock, e.tick);
        while (active && !pending && refresh_len) {
            long double start = deadline > busy_end ? deadline : busy_end;
            uint32_t tick;
            if (start >= now) break;
            if (!us_tick(&clock, start, &tick)) goto done;
            MidiEvent packet = {0}; packet.data = refresh; packet.len = refresh_len;
            long double end = tick_us(&clock, tick) + wire_bytes(&packet) * 320.0L;
            if (end >= now) break;
            if (!eventlist_add_copy(events, tick, refresh, refresh_len, 3000000000u)) goto done;
            busy_end = end;
            deadline = tick_us(&clock, tick) + interval;
        }
        uint32_t wire = wire_bytes(&e);
        if (wire) {
            if (busy_end < now) busy_end = now;
            busy_end += wire * 320.0L;
        }
        if (e.len < 2 || e.data[0] != 0xf0) continue;
        size_t pos = 1; uint32_t len;
        if (!read_varlen_from_buf(e.data, e.len, &pos, &len) ||
            len < 9 || len > e.len - pos) continue;
        const uint8_t *p = e.data + pos;
        if (len == 55 && p[0] == 0x43 && (p[1] & 0xf0) == 0x10 &&
            p[2] == 0x4c && p[3] == 7 && p[4] == 0 && p[5] == 0 && p[54] == 0xf7) {
            memcpy(refresh, e.data, e.len); refresh_len = e.len;
            interval = bitmap16_hold_us; active = 1; pending = 0;
            deadline = now + interval;
            continue;
        }
        if (p[0] != 0x41 || p[2] != 0x45 || p[3] != 0x12) continue;
        uint32_t n = len - 9;
        if (p[4] == 0x20 && p[5] < 16 && p[6] == 0 && n == 108) {
            pending = p[5] != 15;
            if (pending) continue;
            memcpy(refresh, e.data, e.len); refresh_len = e.len;
            interval = 4000000; active = 1;
        } else if (p[4] == 0x10 && p[5] == 1 && p[6] + n <= 64) {
            memcpy(fb + p[6], p + 7, n); memset(known + p[6], 1, n);
            active = 1;
            for (int j = 0; j < 64; j++) if (!known[j]) active = 0;
            if (!active) continue;
            uint8_t *full = make_sc55_event_data(fb, &refresh_len);
            if (!full) goto done;
            memcpy(refresh, full, refresh_len); free(full);
            refresh[3] = p[1]; /* Preserve the device ID. */
            pending = 0; interval = bitmap16_hold_us;
        } else if (p[4] == 0x10 && p[5] == 0x20 && p[6] == 0 && n == 1) {
            /* Page zero returns to the regular display. Other pages are held
             * by repeating their selection, not by replacing page memory. */
            active = p[7] != 0; pending = 0; interval = bitmap16_hold_us;
            memcpy(refresh, e.data, e.len); refresh_len = e.len;
            memset(known, 0, sizeof(known));
        } else continue; /* Text does not change bitmap state or its timer. */
        deadline = now + interval;
    }
    ok = 1;
done:
    free(clock.items);
    return ok;
}
