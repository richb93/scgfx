# scgfx

![scgfx](examples/demo.gif)

scgfx is a tool for working with Roland Sound Canvas graphics data.

Introduced with the original SC-55 in 1991, Roland defined display data via system exclusive messages (SysEx), that allows for 16x16 images to be displayed on the Sound Canvas display. In addition, text could also be displayed in the instrument name area of the display.

This was then expanded in 1994 with the SC-88 to allow 10 different images to be stored and recalled at random via the 'display pages' feature.

The SC-8850 then introduced high resolution 160x64 graphics, using an different (incompatible) format - the SC-8850 can still display the original graphics format too, however.

Whilst creating this tool, I also discovered a hidden image transfer mode on the SC-88, which allows for 'delta' frame updates to be sent to the device - only pixels that are changed are transmitted instead of transmitting full frames.

## Features

* Generates both 16x16 'standard' Sound Canvas graphics data and the later 160x64 'high resolution' graphics data, as used on the SC-8850
* Also generates Yamaha compatible format messages - though most Yamaha devices support the Roland display data, Yamaha have their own format which works in a similar way.
* Encoding and decoding of graphics data to/from MIDI/PBM/TXT
* Ability to generate MIDI files with graphics data only
* Ability to merge graphics data with existing MIDI file
* Ability to encode graphics data to a separate track (format 0 and 1 MIDI) without disturbing existing MIDI data
* Ability to interleave graphics data into a format 0 MIDI file; this is ideal for older MIDI playback devices, such as the Sound Brush SB-55 that do not buffer the file before playback
* Delta encoding (SC-88+ only) - sends only changed pixels rather than full frames, which can greatly reduce file size. scgfx also does a comparison to automatically determine the optimal method to use.
* Simple command line operation
* Additionally, a full scripting language that allows for creation of advanced projects which can include custom defined graphics, loops, videos, and text tracks.
* Finally, a small tool called genscroll is included that generates scrolling text image frames. If run interactively it will ask for an input. Alternatively, the string to encode can be specified on the command line. By default text will be rendered scrolling horizontally one pixel at a time. The command line switch -step <x> can be used to change to to scroll <x> pixels each frame. -speed does the same thing.

## Usage
Build it. Run it - the instructions are self explanatory. Samples are included.


### Selecting a target

Use one `target` directive at the top of an SCG project. Omission defaults to
`sc55`. The CLI uses the same names with `-target`.

| Target | Images | Text | Additional commands |
|---|---|---|---|
| `sc55` | 16×16, complete Roland writes | Roland, up to 32 characters | Basic image animations and holds |
| `sc88` | 16×16, optional delta writes | Roland, up to 32 characters | Stored pages, page animations, display time |
| `sc8850` | 16×16 legacy **and** 160×64, selected per image | Roland, up to 32 characters | Changed-band updates for 160×64 |
| `yamaha` | 16×16, complete Yamaha writes | Yamaha, 32-byte ASCII payload |

For example, both images below retain their native encoding:

```scg
target sc8850
output "mixed.mid"
songlength 3840
at 0 image "wide-160x64.pbm"
at 1536 image "small-16x16.pbm"
at 1920 text "LEGACY IMAGE"
at 2688 image "wide-160x64.pbm"
```

Text commands do not stop or restart bitmap holds. Size selection is also
applied inside `animate images` and named image animations.

## SC-8850 full-screen graphics

`target sc8850` accepts both **160×64** full-screen images and legacy
**16×16** images. Each file's actual dimensions select its encoding: full-screen
`20 ss 00` bands or a complete legacy `10 01 00` write. No image is resized.

```sh
make
make test

# One image, or a sequence in shell filename order:
./scgfx encode -target sc8850 -o logo.mid logo.pbm
./scgfx encode -target sc8850 -fps 13 -o animation.mid frames/frame*.pbm

# Optional human-facing device number (17 by default, wire byte 0x10):
./scgfx encode -target sc8850 -device 17 -o logo.mid logo.pbm

# Force complete frames instead of automatic changed-band updates:
./scgfx encode -target sc8850 -full -fps 1 -o full.mid frames/frame*.pbm

# Add a graphics track to a Format 0/1 song, or interleave into Format 0:
./scgfx encode -target sc8850 -m song.mid -o combined.mid frames/frame*.pbm
./scgfx encode -target sc8850 -interleave -m song.mid -o combined.mid frames/frame*.pbm

# Auto-detect full-screen graphics; export only visible, committed frames:
./scgfx decode animation.mid
./scgfx decode -format ascii animation.mid
./scgfx analyse -dump animation.mid

# Build the bundled moving-block demo from its project and PBM frames:
cd examples
../scgfx compile sc8850_demo.scg
```

Inputs are PBM P1/P4 at exactly 160×64 or 16×16, or text images of either
size (`#` on, `.` off). Mixed-size image animations are supported. PBM `1` means a set display pixel. Images are not
implicitly scaled or cropped. `genscroll` remains a legacy 16x16 image generator;
full-screen image preparation is independent of this encoder.

### Encoding and refresh

Each of the 16 bands contains four complete rows. Six consecutive horizontal
pixels occupy bits 5..0 of each byte, leftmost first. Every row uses 27 bytes;
the last byte has four pixels in bits 5..2 and **zero padding in bits 1..0**.
The packet is:

```text
F0 41 dev 45 12 20 ss 00 [108 data bytes] checksum F7
```

`ss` is 00..0F. The checksum is the negative sum of the three address bytes and
the pixel data, modulo 128. Each packet costs 118 wire bytes; a full frame costs
1,888 bytes. The data byte `dev` is the selected device number minus one.

Writes are buffered: **band 0F triggers the visible refresh**. The encoder sends
all bands for the first frame, then only changed bands, always finishing with
the current bottom-band pixels. A changed bottom band is sent just once.
Identical frames send no SysEx. `-delta` explicitly selects this default policy;
`-full` disables it. This is separate from the legacy SC-88 byte-range delta mode.


## The big dirty secret

I didn't write any code. Other than this readme, scgfx is the result of me discussing and testing out various things with ChatGPT. This was created merely by providing ChatGPT with a copy of the 'Star Games' demo MIDI file that Roland provided with the SC-55 - this was converted to CSV with the excellent csvmidi tool and then uploaded to ChatGPT. After running some tests to determine how each pixel is addressed, a basic proof of concept was created.

It wasn't until quite late into the project that I realised that the Sound Canvas manuals actually described the display data SysEx, as well as the text display. Finally, the page data information was implemented based on the information provided in the SC-88 manual.

scgfx is now at v4.0 as it went from a small C program that could encode a folder of images to what it is now, split out into multiple modules.

I have written zero lines of code. The extent of my input has been tweaking the instructions displayed when run.

## Other miscellaneous notes

### SC-88 pages
Once you send multiple pages to the SC-88, future updates to page 1 (i.e. the normal display data used on the SC-55, and where animation frames are sent to) will not display. To clear page data to allow page 1 to display when updated, just put the unit into standby, then power it back on.
Despite being a newer model, this feature was not carried forward to the SC-8850.

### 'Delta' frame updates
Delta frame updates reduces the amount of MIDI data required by transmitting only the portions of the display that have changed since the previous frame. Rather than simply sending every changed byte individually, scgfx analyses each frame and chooses the most efficient representation. If a single contiguous delta update is smaller than sending the entire 64-byte framebuffer, it emits a partial DT1 update; otherwise it automatically falls back to a full framebuffer write. Frames that are identical to the previous frame are omitted entirely. This approach minimises MIDI bandwidth while avoiding cases where multiple small SysEx messages would actually be larger than a single full-frame update.

Because unchanged frames are omitted, the original animation timing can no longer be determined from the MIDI data alone. To solve this, scgfx embeds a small metadata block containing the original animation parameters, allowing the exact sequence of frames to be reconstructed during decoding. The metadata is stored as a standard MIDI text event, making it completely inert and ignored by MIDI playback devices.

This functionality is not documented by Roland anywhere and was discovered during testing - it has been tested on the SC-88VL, but does not work on the SC-55 or SC55mkII. It appears to have not been carried forward to the SC-8850 either, as it silently fails on this device. Note however that the high resolution graphics mode on the SC-8850 *does* support delta screen updates.

## Device compatibility matrix

| Device | Supports display data? | Supports page data? | Supports 'delta' frames? | Supports high resolution |
|--------|:-----------------------:|:-------------------:|:---------------------------------:|:--------------------------:|
| Roland SC-33 | N | N | N | N |
| Roland SC-55 | Y | N | N | N |
| Roland SC-55 mkII | Y | N | N | N |
| Roland SC-88VL | Y | Y | Y | N |
| Roland SC-8850 | Y | N | N | Y |
| Roland SC-880 | ? | ? | ? | ? |
| YAMAHA MU15 | Y* | N | N | N |
| YAMAHA MU80 | Y | N | N | N |
| YAMAHA MU100R | Y* | N | N | N  |

\* Device must be in **TG300B mode**.

### Holding static graphics

SCG projects default to `hold on`. During a static hold the compiler refreshes
SC-8850 160×64 graphics every 4 seconds (bottom band only), and Roland/Yamaha 16×16
graphics every 1.5 seconds (complete image, or the current stored-page selection).
Ordinary graphics updates restart the refresh countdown. `page 0` stops the preceding graphic's hold. Text commands leave bitmap
refreshes and their countdown untouched; text is not automatically repeated.

Use `hold off` at the top of a project to allow the device's normal timeout.
This suppresses keepalives; it does not clear the screen. Existing `time`
commands still go to the device; use `hold off` when you want their timeout
behaviour without automatic refresh.

Use `songlength` to give the final image a finite hold duration:

```scg
target sc8850
output "held.mid"
hold on
songlength 3840
at 0 image "picture.pbm"
```

Without an input MIDI, 3840 project ticks is 20 seconds at 120 BPM/96 PPQN.
With an input MIDI, ticks use its division and tempo map; its silent end tail
also counts toward the hold duration. Without a specified duration, refreshes
end at the last scheduled event/frame. A MIDI file cannot hold indefinitely,
and the display times out naturally after refreshes stop.

Keepalives use available MIDI wire-time gaps and never commit a partially
uploaded SC-8850 frame. A saturated MIDI stream can delay a refresh; reserve
some bandwidth if uninterrupted visibility is essential.

### Yamaha XG / MU-series bitmaps and text

Select Yamaha encoding with `-target yamaha` (`-yamaha` remains a CLI alias):

```sh
./scgfx encode -target yamaha -fps 10 -o yamaha.mid frames/*.pbm
./scgfx encode -target yamaha -m song.mid -o yamaha-song.mid frames/*.pbm
```

PBM P1/P4 and the existing 16×16 `#`/`.` text images are supported. Normal
merge preserves the source Format 0/1 tracks and adds a graphics track;
`-interleave` supports Format 0. Yamaha animation timing follows the source
tempo map. `-device 1..16` selects the device
(default 1, encoded as Yamaha device number 0).

For SCG projects use `target yamaha`:

```scg
target yamaha
output "yamaha.mid"
songlength 1920
at 0 image "picture.pbm"
at 96 text "HELLO YAMAHA"
```

This holds the image for ten seconds with standalone project's 96 PPQN timing.
Named image animations, `animate images`, `repeat` and `loop` also work.
`hold on` is the default: resend the complete current image every 1.5 seconds when
ordinary frames are not already refreshing it. This matches Roland 16×16
holding and leaves a margin before the approximately two-second timeout.
`hold off` disables those extra messages in a project. As with Roland, use `songlength` or an input song's end
to define a final hold; no refreshes continue beyond the generated timeline.
CLI encoding holds the final frame for one frame period, or until the input
song ends, whichever is later.
## Bouncing image animations

Add `bounce` to play the source images forward and then backward. It works
with 16×16 images on all targets and 160×64 images on `sc8850`, through either
named animations or `animate images`:

```text
animation motion "frames/*.pbm"
at 0 play motion fps 13 bounce
```

For source frames A B C D, one bounce plays A B C D C B A. Endpoints are not
repeated at direction changes. `bounce repeat 3` plays three complete round
trips, sharing the A frame between trips. `bounce loop` continues until the
input MIDI ends or `songlength` is reached; it requires an end time and does
not emit a frame at or after that time. There is no separate stop command.

```text
at 0 animate images "frames/*.pbm" fps 13 bounce repeat 3
```

A single-image bounce plays that image once per repetition. Existing hold
and bandwidth rules still apply. Bounce is for image animations, not SC-88
stored-page animations. The SC-8850 demo uses 37 source images to produce its
original 73-frame round trip, followed by the timeout gap and 16×16 count.
