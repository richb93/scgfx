#ifndef SC8850_H
#define SC8850_H

#define SC8850_WIDTH 160
#define SC8850_HEIGHT 64
#define SC8850_BAND_BYTES 108
#define SC8850_FRAME_BYTES 1728
#define SC8850_WIRE_BYTES 118
#define SC8850_PACKET_US 39000 /* 37.76 ms wire time plus a small margin. */

typedef struct {
    uint32_t tick, order;
    uint32_t event_len; /* 0: full-screen image; otherwise legacy SMF event in fb. */
    uint8_t fb[SC8850_FRAME_BYTES];
} Sc8850Frame;

typedef struct {
    Sc8850Frame *items;
    size_t count, cap;
} Sc8850Frames;

int sc8850_queue_image(Sc8850Frames *frames, const char *path,
                      uint32_t tick, uint32_t order);
int sc8850_queue_event(Sc8850Frames *frames, const MidiEvent *event);
int sc8850_schedule(Sc8850Frames *frames, EventList *events,
                   uint16_t division, int device_id, int full);
int sc8850_animation_tick(EventList *events, uint16_t division, uint32_t start,
                          uint64_t index, int fps, uint32_t *tick);
int sc8850_encode(int argc, char **argv);
int sc8850_decode(const GfxWriteList *writes, const char *dir, int ascii,
                 uint32_t grid);
int sc8850_has_writes(const GfxWriteList *writes);
void sc8850_analyse(const GfxWriteList *writes);

int display_hold_events(EventList *events, uint16_t division);

#endif
