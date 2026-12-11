"""Image bounce ordering, timing, boundaries and target compatibility."""
from test_sc8850 import BIN, parse, snapshots, midi
from pathlib import Path
import subprocess
import tempfile
import unittest

class BounceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)
        for n in range(4):
            self.image(f'f{n}.pbm', 16, 16, n)
    def image(self, name, w, h, n):
        (self.d / name).write_text(f'P1\n{w} {h}\n' + ' '.join(
            str(int(x == n and y == 0)) for y in range(h) for x in range(w)))
    def compile(self, body, ok=True):
        (self.d / 'test.scg').write_text('output "out.mid"\nhold off\n' + body + '\n')
        p = subprocess.run([str(BIN), 'compile', 'test.scg'], cwd=self.d,
                           capture_output=True, text=True)
        self.assertEqual(p.returncode == 0, ok, p.stdout + p.stderr)
        if ok:
            _, division, tracks = parse(self.d / 'out.mid')
            return [(t * 96 / division,e) for track in tracks for t,e in track if e[0] == 240]
    def test_round_trips_all_targets(self):
        for target in ('sc55', 'sc88', 'sc8850', 'yamaha'):
            reference = self.compile(f'target {target}\nat 0 animate images "f*.pbm" fps 1')
            for repeat in (1, 3):
                events = self.compile(f'target {target}\nanimation a "f*.pbm"\n'
                    f'at 0 play a fps 1 bounce repeat {repeat}')
                seq = [0,1,2,3,2,1] * repeat + [0]
                self.assertEqual([e for t,e in events], [reference[i][1] for i in seq])
                self.assertEqual([t for t,e in events], [192*i for i in range(len(seq))])
    def test_direct_loop_stops_at_end(self):
        for target in ('sc55', 'sc8850', 'yamaha'):
            events = self.compile(f'target {target}\nsonglength 1500\n'
                'at 0 animate images "f*.pbm" fps 1 bounce loop')
            self.assertEqual([t for t,e in events], list(range(0,1500,192)))
            self.assertEqual(events[0][1], events[6][1])
            self.assertEqual(events[1][1], events[7][1])
    def test_one_and_two_frames(self):
        for pattern, expected in [('f0.pbm',[0,0,0]), ('f[01].pbm',[0,1,0,1,0,1,0])]:
            ref = self.compile('at 0 animate images "f*.pbm" fps 1')
            events = self.compile(f'at 0 animate images "{pattern}" fps 1 bounce repeat 3')
            self.assertEqual([e for t,e in events],[ref[i][1] for i in expected])
        events = self.compile('songlength 600\nat 0 animate images "f0.pbm" fps 1 bounce loop')
        self.assertEqual([t for t,e in events],[0,192,384,576])
    def test_high_resolution(self):
        for n in range(4): self.image(f'h{n}.pbm',160,64,n)
        events = self.compile('target sc8850\nat 0 animate images "h*.pbm" fps 1 bounce')
        expected = [bytes(int(x == n and y == 0) for y in range(64) for x in range(160))
                    for n in [0,1,2,3,2,1,0]]
        self.assertEqual(snapshots(events), expected)
    def test_loop_with_tempo_changes_and_input_end(self):
        (self.d / 'music.mid').write_bytes(midi([
            (0, b'\xff\x51\x03\x07\xa1\x20'),
            (960, b'\xff\x51\x03\x0f\x42\x40')], end=2400))
        for target in ('sc55', 'sc8850', 'yamaha'):
            events = self.compile(f'target {target}\ninput "music.mid"\n'
                'at 0 animate images "f*.pbm" fps 1 bounce loop')
            # 1 s/frame: first 960 ticks, then 480 ticks at the slower tempo.
            self.assertEqual([t for t,e in events], [0,192,288,384])

    def test_rejections_preserve_output(self):
        for body in ['at 0 animate images "f*.pbm" bounce bounce',
                     'at 0 animate images "f*.pbm" bounce loop',
                     'target sc88\npage 1 "f0.pbm"\nat 0 animate pages 1-1 bounce',
                     'target sc88\npageanim a 1-1\nat 0 play a bounce']:
            (self.d / 'out.mid').write_bytes(b'keep')
            self.compile(body, ok=False)
            self.assertEqual((self.d / 'out.mid').read_bytes(), b'keep')

if __name__ == '__main__': unittest.main(verbosity=2)
