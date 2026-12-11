#include "scgfx_internal.h"

/* scgfx pixels use [x][y], not the [y][x] convention in the supplied spec. */
uint8_t *make_yamaha_event(uint8_t pixels[16][16], int device, uint32_t *len) {
    uint8_t *e = calloc(57, 1);
    if (!e) return NULL;
    const uint8_t header[] = {0xf0, 0x37, 0x43, 0x10, 0x4c, 7, 0, 0};
    memcpy(e, header, sizeof(header));
    e[3] |= device;
    for (int y = 0; y < 16; y++)
        for (int x = 0; x < 16; x++)
            if (pixels[x][y]) e[8 + (x / 7) * 16 + y] |= 1 << (6 - x % 7);
    e[56] = 0xf7;
    *len = 57;
    return e;
}

/* Gather tempo and end-of-song information without changing source tracks.
 * Interleave retains all events; normal merge preserves original track bytes. */
static int yamaha_music(const uint8_t *data, size_t size, EventList *events,
                        uint16_t *division, int interleave) {
    if (size < 14 || memcmp(data, "MThd", 4)) return 0;
    uint32_t h = read_be32(data + 4);
    if (h < 6 || h > size - 8) return 0;
    uint16_t fmt = read_be16(data + 8), tracks = read_be16(data + 10);
    *division = read_be16(data + 12);
    if (fmt > 1 || !tracks || (interleave && (fmt || tracks != 1))) {
        fprintf(stderr, "Yamaha merge needs Format 0/1; -interleave needs Format 0\n");
        return 0;
    }
    size_t pos = 8 + h;
    uint32_t end = 0, order = 0;
    for (unsigned t = 0; t < tracks; t++) {
        if (pos + 8 > size || memcmp(data + pos, "MTrk", 4)) return 0;
        uint32_t n = read_be32(data + pos + 4), last = 0;
        if (n > size - pos - 8) return 0;
        EventList track = {0};
        if (!parse_format0_track_events(data + pos + 8, n, &track, &last)) {
            eventlist_free(&track); return 0;
        }
        if (last > end) end = last;
        for (size_t i = 0; i < track.count; i++) {
            MidiEvent *e = &track.events[i];
            int tempo = e->len == 6 && e->data[0] == 255 && e->data[1] == 0x51;
            if ((interleave || tempo) &&
                !eventlist_add_copy(events, e->tick, e->data, e->len, order++)) {
                eventlist_free(&track); return 0;
            }
        }
        eventlist_free(&track); pos += 8 + n;
    }
    const uint8_t marker[] = {255, 6, 0};
    return eventlist_add_copy(events, end, marker, sizeof(marker), order);
}

int yamaha_encode(int argc, char **argv) {
    int fps = DEFAULT_FPS, device = 0, interleave = 0, verbose = 0, arg = 2;
    const char *input = NULL, *output = NULL;
    EventList events = {0}; uint16_t division = 24000;
    uint8_t *music = NULL; size_t music_size = 0;
    FILE *out = NULL; int result = 1;
    while (arg < argc && argv[arg][0] == '-') {
        const char *opt = argv[arg++];
        if (!strcmp(opt, "-yamaha")) continue;
        if (!strcmp(opt, "-interleave")) { interleave = 1; continue; }
        if (!strcmp(opt, "-v") || !strcmp(opt, "-verbose") || !strcmp(opt, "-vv")) { verbose = 1; continue; }
        if (strcmp(opt, "-fps") && strcmp(opt, "-device") && strcmp(opt, "-m") && strcmp(opt, "-o")) {
            fprintf(stderr, "Unsupported Yamaha option: %s (full 16x16 frames only)\n", opt); goto done;
        }
        if (arg == argc) { fprintf(stderr, "Missing value after %s\n", opt); goto done; }
        const char *value = argv[arg++];
        if (!strcmp(opt, "-m")) input = value;
        else if (!strcmp(opt, "-o")) output = value;
        else {
            char tail; int n;
            if (sscanf(value, "%d%c", &n, &tail) != 1 || n < 1 ||
                (!strcmp(opt, "-device") && n > 16)) {
                fprintf(stderr, "Invalid %s value: %s\n", opt, value); goto done;
            }
            if (!strcmp(opt, "-fps")) fps = n; else device = n - 1;
        }
    }
    if (!output || arg == argc || (interleave && !input)) {
        fprintf(stderr, "Usage: scgfx encode -yamaha [-fps N] [-device 1..16] [-m song.mid] [-interleave] -o out.mid frames...\n"); goto done;
    }
    if (fps > 55) { fprintf(stderr, "Yamaha FPS exceeds standard MIDI bandwidth (56 bytes/frame)\n"); goto done; }
    if (input && (!read_file(input, &music, &music_size) ||
                  !yamaha_music(music, music_size, &events, &division, interleave))) goto done;
    for (int i = arg; i < argc; i++) {
        uint8_t pixels[16][16]; uint32_t tick, len;
        if (!load_frame(argv[i], pixels) ||
            !sc8850_animation_tick(&events, division, 0, i - arg, fps, &tick)) goto done;
        if (verbose) printf("Yamaha frame %d: %s @ tick %u\n", i - arg + 1, argv[i], tick);
        uint8_t *e = make_yamaha_event(pixels, device, &len);
        if (!e) goto done;
        if (!eventlist_add_take(&events, tick, e, len, 2000000000u + i - arg)) { free(e); goto done; }
    }
    /* Give the last frame one frame period, or hold until the source song ends. */
    uint32_t end;
    if (!sc8850_animation_tick(&events, division, 0, argc - arg, fps, &end)) goto done;
    const uint8_t marker[] = {255, 6, 0};
    if (!eventlist_add_copy(&events, end, marker, sizeof(marker), 3000000000u) ||
        !display_hold_events(&events, division)) goto done;
    if (!input || interleave) {
        result = write_format0_from_events(output, &events, division) ? 0 : 1;
        goto done;
    }
    /* Append a graphics track; leave every original track byte-for-byte intact. */
    out = fopen(output, "wb");
    if (!out) { perror(output); goto done; }
    if (!copy_existing_midi_as_type1(out, music, music_size, &division)) goto done;
    qsort(events.events, events.count, sizeof(MidiEvent), compare_events);
    fwrite("MTrk", 1, 4, out);
    long size_pos = ftell(out); write_be32(out, 0); long start = ftell(out);
    uint32_t prev = 0;
    for (size_t i = 0; i < events.count; i++) {
        MidiEvent *e = &events.events[i];
        /* Original tracks already contain the tempo map. */
        if (e->len == 6 && e->data[0] == 255 && e->data[1] == 0x51) continue;
        write_varlen(out, e->tick - prev); fwrite(e->data, 1, e->len, out); prev = e->tick;
    }
    const uint8_t eot[] = {0,255,47,0}; fwrite(eot, 1, sizeof(eot), out);
    long finish = ftell(out); fseek(out, size_pos, SEEK_SET); write_be32(out, finish - start);
    result = ferror(out) ? 1 : 0;
done:
    if (out && fclose(out)) result = 1;
    free(music); eventlist_free(&events);
    if (!result) printf("Generated %s (Yamaha XG 16x16)\n", output);
    return result;
}

/* Text and bitmap displays are independent. Pad short messages with spaces;
 * truncate long messages like the Roland project text command. */
uint8_t *make_yamaha_text_event(const char *text, int device, uint32_t *len) {
    for (const unsigned char *p = (const unsigned char *)text; *p; p++) {
        if (*p < 0x20 || *p > 0x7e) {
            fprintf(stderr, "Yamaha text requires printable ASCII characters\n");
            return NULL;
        }
    }
    uint8_t *e = malloc(41);
    if (!e) return NULL;
    const uint8_t header[] = {0xf0, 0x27, 0x43, 0x10, 0x4c, 6, 0, 0};
    memcpy(e, header, sizeof(header)); e[3] |= device;
    memset(e + 8, ' ', 32);
    size_t n = strlen(text);
    if (n > 32) n = 32;
    memcpy(e + 8, text, n);
    e[40] = 0xf7; *len = 41;
    return e;
}
