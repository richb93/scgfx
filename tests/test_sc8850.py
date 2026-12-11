"""End-to-end tests using an independent SMF reader and display model.

Run with make test. Requires only Python's standard library and built scgfx.
SCGFX_TEST_BIN can select a sanitizer build.
"""
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
BIN = Path(os.environ.get("SCGFX_TEST_BIN", ROOT / "scgfx")).resolve()


def vlq(n):
    out = [n & 127]
    n >>= 7
    while n:
        out.insert(0, 128 | (n & 127))
        n >>= 7
    return bytes(out)


def midi(events, division=480, end=None):
    track = bytearray()
    prev = 0
    for tick, event in sorted(events, key=lambda e: e[0]):
        track += vlq(tick - prev) + event
        prev = tick
    track += vlq((end if end is not None else prev) - prev) + b'\xff\x2f\0'
    return (b'MThd' + struct.pack('>IHHH', 6, 0, 1, division) +
            b'MTrk' + struct.pack('>I', len(track)) + track)


def parse(path):
    raw = Path(path).read_bytes()
    assert raw[:4] == b'MThd'
    _, fmt, ntracks, div = struct.unpack('>IHHH', raw[4:14])
    pos = 8 + int.from_bytes(raw[4:8], 'big')
    tracks = []
    for _ in range(ntracks):
        assert raw[pos:pos + 4] == b'MTrk'
        size = int.from_bytes(raw[pos + 4:pos + 8], 'big')
        data = raw[pos + 8:pos + 8 + size]
        assert len(data) == size
        p = tick = running = 0
        events = []

        def number():
            nonlocal p
            n = 0
            for _ in range(4):
                c = data[p]
                p += 1
                n = (n << 7) | (c & 127)
                if c < 128:
                    return n
            raise AssertionError('invalid VLQ')

        while p < size:
            tick += number()
            status = data[p]
            if status >= 128:
                p += 1
            else:
                status = running
                assert status
            if status == 255:
                kind = data[p]
                p += 1
                n = number()
                payload = data[p:p + n]
                p += n
                event = bytes([255, kind]) + vlq(n) + payload
                running = 0
            elif status in (240, 247):
                n = number()
                event = bytes([status]) + data[p:p + n]  # wire representation
                p += n
                running = 0
            else:
                n = 1 if status >> 4 in (12, 13) else 2
                assert 128 <= status < 240
                event = bytes([status]) + data[p:p + n]
                p += n
                running = status
            events.append((tick, event))
        tracks.append(events)
        pos += size + 8
    assert pos == len(raw)
    return fmt, div, tracks


def packets(path):
    _, div, tracks = parse(path)
    return div, sorted([(t, e) for track in tracks for t, e in track
                         if e[:2] == b'\xf0\x41' and e[3:6] == b'\x45\x12\x20'],
                        key=lambda x: x[0])


def snapshots(messages):
    fb = bytearray(1728)
    images = []
    for _, msg in messages:
        assert len(msg) == 118 and msg[-1] == 247
        assert sum(msg[5:-1]) % 128 == 0
        assert all(b < 64 for b in msg[8:-2])
        section = msg[6]
        assert section < 16 and msg[7] == 0
        for r in range(4):
            assert msg[8 + r * 27 + 26] & 3 == 0
        fb[section * 108:(section + 1) * 108] = msg[8:-2]
        if section == 15:
            images.append(bytes((fb[y * 27 + x // 6] >> (5 - x % 6)) & 1
                                for y in range(64) for x in range(160)))
    return images


class DisplayTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def runsc(self, *args, ok=True):
        p = subprocess.run([str(BIN), *map(str, args)], cwd=self.dir,
                           capture_output=True, text=True)
        if ok:
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        else:
            self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
        return p

    def image(self, name, pixels=None, form='P4', crlf=False):
        p = bytes(pixels if pixels is not None else [0] * 10240)
        path = self.dir / name
        if form == 'txt':
            path.write_text(''.join(''.join('#' if v else '.' for v in p[y*160:(y+1)*160]) + '\n'
                                    for y in range(64)))
        elif form == 'P1':
            path.write_text('P1\n# dimensions\n160 64\n' + ' '.join(map(str, p)))
        else:
            raster = bytes(sum(p[i+k] << (7-k) for k in range(8)) for i in range(0, len(p), 8))
            path.write_bytes((b'P4\r\n160 64\r\n' if crlf else b'P4\n160 64\n') + raster)
        return path

    def encode(self, files, *opts):
        out = self.dir / 'out.mid'
        self.runsc('encode', '-target', 'sc8850', *opts, '-o', out, *files)
        return out

    def test_full_frame_formats_edges_padding_and_decode(self):
        p = bytes(int(x in (0, 159) or y in (0, 63) or (x*17+y*13) % 31 == 0)
                  for y in range(64) for x in range(160))
        for form in ('P4', 'P1', 'txt'):
            out = self.encode([self.image('image.' + form, p, form, crlf=True)])
            _, msgs = packets(out)
            self.assertEqual([m[6] for _, m in msgs], list(range(16)))
            self.assertEqual(snapshots(msgs), [p])
        self.runsc('decode', '-format', 'ascii', out)
        expected = ''.join(''.join('#' if v else '.' for v in p[y*160:(y+1)*160]) + '\n'
                           for y in range(64))
        self.assertEqual((self.dir/'out/frame0001.txt').read_text(), expected)
        result = self.runsc('analyse', '-dump', out)
        self.assertIn('Visible refreshes (band 0F): 1', result.stdout)
        self.assertIn('(display refresh)', result.stdout)

    def test_dirty_bands_duplicates_bottom_only_and_restoration(self):
        blank = bytearray(10240)
        a = blank.copy(); a[0] = a[159] = 1
        b = blank.copy(); b[4*160+159] = 1
        c = b.copy(); c[-1] = 1
        images = [blank, a, a, b, c, blank]
        out = self.encode([self.image(f'{i}.pbm', p) for i, p in enumerate(images)])
        _, msgs = packets(out)
        self.assertEqual([m[6] for _, m in msgs], list(range(16)) + [0,15,0,1,15,15,1,15])
        self.assertEqual(snapshots(msgs), list(map(bytes, [blank, a, b, c, blank])))

    def test_full_override_and_device(self):
        frame = self.image('one.pbm')
        out = self.encode([frame, frame], '-full', '-device', '32')
        _, msgs = packets(out)
        self.assertEqual(len(msgs), 32)
        self.assertTrue(all(m[2] == 31 for _, m in msgs))
        self.runsc('decode', out)
        self.assertEqual(len(list((self.dir/'out').glob('*.pbm'))), 2)

    def test_13fps_and_full_frame_throttling(self):
        files = []
        for i in range(27):
            p = bytearray(10240); p[44*160+i] = 1
            files.append(self.image(f'{i}.pbm', p))
        out = self.encode(files, '-fps', '13')
        div, msgs = packets(out)
        times = [t / (2*div) for t, _ in msgs]
        self.assertTrue(all(b-a >= .03776-1e-9 for a,b in zip(times, times[1:])))
        commits = [t/(2*div) for t,m in msgs if m[6]==15][1:]
        self.assertAlmostEqual(commits[-1]-commits[0], 25/13, delta=1/div)
        out = self.encode(files[:4], '-fps', '1000', '-full')
        div, msgs = packets(out)
        self.assertEqual(len(msgs),64)
        self.assertTrue(all((b[0]-a[0])/(2*div)>=.03776-1e-9 for a,b in zip(msgs,msgs[1:])))

    def test_decoder_waits_for_commit(self):
        out = self.encode([self.image('blank.pbm')])
        _, msgs = packets(out)
        top = bytearray(msgs[0][1]);top[8]=32;top[-2]=(-sum(top[5:-2]))&127
        mid = bytearray(msgs[8][1]);mid[8]=32;mid[-2]=(-sum(mid[5:-2]))&127
        wire = [m for _,m in msgs]+[bytes(top),bytes(mid),msgs[-1][1]]
        ticks=list(range(16))+[4800,8640,12480]
        source=self.dir/'buffered.mid'
        source.write_bytes(midi([(t,b'\xf0'+vlq(len(m)-1)+m[1:]) for t,m in zip(ticks,wire)]))
        self.runsc('decode',source)
        self.assertEqual(len(list((self.dir/'buffered').glob('*.pbm'))),2)
        # A trailing uncommitted band must not create another visible frame.
        source=self.dir/'pending.mid'
        source.write_bytes(midi([(t,b'\xf0'+vlq(len(m)-1)+m[1:]) for t,m in zip(ticks[:-1],wire[:-1])]))
        self.runsc('decode',source)
        self.assertEqual(len(list((self.dir/'pending').glob('*.pbm'))),1)

    def test_invalid_images_and_parameters_do_not_truncate_output(self):
        out=self.dir/'out.mid';out.write_bytes(b'keep me')
        bad=self.dir/'bad.pbm';bad.write_bytes(b'P4\n17 16\n'+bytes(48))
        for args in [[], ['-fps','0'], ['-device','33']]:
            self.runsc('encode','-target','sc8850',*args,'-o',out,bad,ok=False)
            self.assertEqual(out.read_bytes(),b'keep me')
        bad.write_bytes(b'P4\n160 64\n'+bytes(1279))
        self.runsc('encode','-target','sc8850','-o',out,bad,ok=False)
        self.assertEqual(out.read_bytes(),b'keep me')

    def test_music_merge_tempo_bandwidth_and_original_tracks(self):
        src=self.dir/'music.mid'
        events=[(0,b'\xff\x51\x03\x07\xa1\x20'),
                (0,b'\x90\x3c\x64'),(96,b'\x80\x3c\0'),
                (192,b'\xff\x51\x03\x03\xd0\x90'),
                (200,b'\x90\x40\x64'),(240,b'\x80\x40\0')]
        src.write_bytes(midi(events,division=96,end=768))
        frame=self.image('image.pbm')
        for interleave in (False,True):
            args=['-m',src]+(['-interleave'] if interleave else [])
            out=self.encode([frame],*args)
            fmt,div,tracks=parse(out)
            self.assertEqual(fmt,0 if interleave else 1)
            if not interleave:self.assertEqual(tracks[0],parse(src)[2][0])
            all_events=sorted([e for tr in tracks for e in tr],key=lambda e:e[0])
            for e in events:self.assertIn(e,all_events)
            self.assertGreaterEqual(max(t for t,_ in all_events),768)
            # Independent real-time converter for the tempo change at tick 192.
            def seconds(t):return t/192 if t<=192 else 1+(t-192)/384
            intervals=[]
            for t,e in all_events:
                if e[0]!=255:intervals.append((seconds(t),seconds(t)+len(e)*.00032))
            self.assertTrue(all(b[0]>=a[1]-1e-9 for a,b in zip(intervals,intervals[1:])))

    def test_compile_sorts_frames_and_named_animation(self):
        a=bytearray(10240);a[159]=1
        self.image('a.pbm',a);self.image('b.pbm')
        project=self.dir/'test.scg'
        project.write_text('target sc8850\noutput "compiled.mid"\n'
                           'animation bounce "[ab].pbm"\n'
                           'at 960 image "b.pbm"\nat 0 play bounce fps 4 repeat 2\n')
        self.runsc('compile',project)
        _,msgs=packets(self.dir/'compiled.mid')
        self.assertEqual(snapshots(msgs),[bytes(a),bytes(10240),bytes(a),bytes(10240),bytes(10240)])
        project.write_text('target sc8850\noutput "loop.mid"\nsonglength 192\n'
                           'at 0 animate images "[ab].pbm" fps 4 loop\n')
        self.runsc('compile',project)
        self.assertEqual(len(snapshots(packets(self.dir/'loop.mid')[1])),4)
        project.write_text('target sc8850\noutput "bad.mid"\nat 0 page 1\n')
        self.runsc('compile',project,ok=False)

    def test_bad_sysex_checksum_and_size_are_not_decoded(self):
        out=self.encode([self.image('image.pbm')]);_,msgs=packets(out)
        for what in ('checksum','size'):
            wire=bytearray(msgs[-1][1])
            if what=='checksum':wire[-2]^=1
            else:
                del wire[8]
                wire[-2]=(-sum(wire[5:-2]))&127
            source=self.dir/(what+'.mid')
            source.write_bytes(midi([(0,b'\xf0'+vlq(len(wire)-1)+wire[1:])]))
            self.runsc('decode',source,ok=False)

    def test_binary_raster_whitespace_and_grid_sampling(self):
        # Header parsing must not eat a leading newline, space or '#' pixel byte.
        for first in (10, 32, 35):
            src=self.dir/'binary.pbm'
            src.write_bytes(b'P4\n160 64\n'+bytes([first])+bytes(1279))
            out=self.encode([src])
            image=snapshots(packets(out)[1])[0]
            self.assertEqual(list(image[:8]),[(first>>(7-i))&1 for i in range(8)])
        a=bytearray(10240);a[0]=1
        out=self.encode([self.image('a.pbm'),self.image('b.pbm',a)],'-fps','1')
        self.runsc('decode','-grid','24000','-format','ascii',out)
        files=sorted((self.dir/'out').glob('*.txt'))
        self.assertGreaterEqual(len(files),3)
        self.assertTrue(all('#' not in p.read_text() for p in files[:-1]))
        self.assertTrue(files[-1].read_text().startswith('#'))

    def test_reject_conflicting_display_and_smpte(self):
        frame=self.image('blank.pbm')
        out=self.encode([frame])
        conflict=self.dir/'conflict.mid';conflict.write_bytes(out.read_bytes())
        result=self.runsc('encode','-target','sc8850','-m',conflict,'-o',self.dir/'bad.mid',frame,ok=False)
        self.assertIn('already contains Roland display',result.stderr)
        smpte=self.dir/'smpte.mid';smpte.write_bytes(midi([],division=0xe728))
        result=self.runsc('encode','-target','sc8850','-m',smpte,'-o',self.dir/'bad.mid',frame,ok=False)
        self.assertIn('SMPTE',result.stderr)

    def test_legacy_mode_still_round_trips(self):
        frame=self.dir/'legacy.pbm'
        frame.write_text('P1\n16 16\n'+' '.join(str(int(i%17==0)) for i in range(256)))
        self.runsc('encode','-target','sc88','-delta','-o','legacy.mid',frame,frame)
        self.runsc('decode','legacy.mid')
        files=sorted((self.dir/'legacy').glob('*.pbm'))
        self.assertEqual(len(files),2)
        self.assertEqual(files[0].read_bytes(),files[1].read_bytes())

    def test_project_13fps_fine_timing(self):
        for i in range(26):
            p=bytearray(10240);p[44*160+i]=1
            self.image(f'anim{i:02}.pbm',p)
        project=self.dir/'motion.scg'
        # Preload the same first image before beginning the animation.
        project.write_text('target sc8850\noutput "motion.mid"\nat 0 image "anim00.pbm"\n'
                           'at 192 animate images "anim*.pbm" fps 13\n')
        self.runsc('compile',project)
        div,msgs=packets(self.dir/'motion.mid')
        self.assertEqual(div,24000)
        commits=[t/(2*div) for t,m in msgs if m[6]==15][1:]
        self.assertAlmostEqual(commits[-1]-commits[0],24/13,delta=1/div)



class HoldTests(unittest.TestCase):
    def compile_project(self, extra='', target=True, tail=3840, timeline=None):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = Path(self.tmp.name)
        w, h = (160,64) if target else (16,16)
        (d/'frame.pbm').write_text(f'P1\n{w} {h}\n' + ('1 '*w+'\n')*h)
        (d/'test.scg').write_text(('target sc8850\n' if target else '') +
            'output "test.mid"\n' + f'songlength {tail}\n' + extra + '\n' +
            (timeline or 'at 0 image "frame.pbm"\n'))
        result = subprocess.run([str(BIN),'compile','test.scg'],cwd=d,capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)
        _,div,tracks=parse(d/'test.mid')
        return div,tracks[0]

    def test_8850_default_hold_and_off(self):
        div,events=self.compile_project()
        syx=[(t,e) for t,e in events if e[0]==240]
        self.assertEqual(len(syx),20) # initial 16 + four keepalives
        for (t,e),(prev,old) in zip(syx[16:],syx[15:]):
            self.assertEqual(e,syx[15][1])
            self.assertAlmostEqual((t-prev)/(2*div),4,delta=1/div)
        self.assertEqual(events[-1][0],20*2*div)
        _,off=self.compile_project('hold off')
        self.assertEqual(sum(e[0]==240 for _,e in off),16)

    def test_legacy_hold_and_replacement(self):
        div,events=self.compile_project(target=False)
        syx=[(t,e) for t,e in events if e[0]==240]
        self.assertEqual(len(syx),14)
        self.assertTrue(all(e==syx[0][1] for _,e in syx))
        self.assertEqual(syx[1][0],288)
        _,events=self.compile_project(target=False,timeline='at 0 image "frame.pbm"\nat 600 text "DONE"\n')
        graphics=[(t,e) for t,e in events if e[:1]==b'\xf0' and e[5:8]==b'\x10\x01\x00']
        self.assertEqual([t for t,e in graphics],list(range(0,3840,288)))
        self.assertTrue(all(e==graphics[0][1] for t,e in graphics))
        text=[(t,e) for t,e in events if e[:1]==b'\xf0' and e[5:8]==b'\x10\x00\x00']
        self.assertEqual(len(text),1)
        self.assertEqual(text[0][0],600)

    def test_delta_refresh_and_page_stop(self):
        div,events=self.compile_project('target sc88\ndelta on',target=False,
            timeline='at 0 image "frame.pbm"\nat 96 image "frame.pbm"\n')
        syx=[(t,e) for t,e in events if e[0]==240]
        self.assertTrue(all(len(e)==74 for _,e in syx))
        self.assertEqual(syx[1][0],288) # omitted identical frame must not reset timer
        _,events=self.compile_project('target sc88',target=False,
            timeline='at 0 page 1\nat 600 page 0\n')
        syx=[(t,e) for t,e in events if e[0]==240]
        self.assertEqual([t for t,e in syx],[0,288,576,600])
        self.assertEqual(syx[-1][1][8],0)

    def test_input_tempo_and_silent_tail(self):
        # A 10-second song: first 2 s at 120 BPM, then 60 BPM.
        self.tmp = tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        d=Path(self.tmp.name)
        (d/'song.mid').write_bytes(midi([(0,b'\xff\x51\x03\x07\xa1\x20'),
            (1920,b'\xff\x51\x03\x0f\x42\x40')],division=480,end=5760))
        (d/'frame.pbm').write_text('P1\n16 16\n'+('1 '*16+'\n')*16)
        (d/'test.scg').write_text('input "song.mid"\noutput "test.mid"\nat 0 image "frame.pbm"\n')
        p=subprocess.run([str(BIN),'compile','test.scg'],cwd=d,capture_output=True,text=True)
        self.assertEqual(p.returncode,0,p.stderr)
        _,_,tracks=parse(d/'test.mid');ev=tracks[0]
        times=[t/960 if t<=1920 else 2+(t-1920)/480 for t,e in ev if e[0]==240]
        self.assertEqual(times,[0,1.5,3,4.5,6,7.5,9])
        self.assertEqual(ev[-1][0],5760)

if __name__ == '__main__':
    unittest.main(verbosity=2)
