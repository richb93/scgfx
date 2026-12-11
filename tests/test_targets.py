"""Target capabilities and mixed-resolution SC-8850 regression coverage."""
from test_sc8850 import BIN, midi, parse, snapshots
from pathlib import Path
import subprocess
import tempfile
import unittest

class TargetTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.d=Path(self.tmp.name)
        self.small={(0,0),(6,8),(15,15)}
        self.large={(0,0),(159,63),(100,21)}
        self.image('small.pbm',16,16,self.small)
        self.image('large.pbm',160,64,self.large)
    def image(self,name,w,h,on):
        (self.d/name).write_text(f'P1\n{w} {h}\n'+'\n'.join(' '.join(str(int((x,y) in on)) for x in range(w)) for y in range(h))+'\n')
    def runsc(self,*args,ok=True):
        p=subprocess.run([str(BIN),*map(str,args)],cwd=self.d,capture_output=True,text=True)
        self.assertEqual(p.returncode==0,ok,p.stdout+p.stderr)
    def project(self,body,ok=True):
        (self.d/'test.scg').write_text('output "out.mid"\n'+body+'\n')
        self.runsc('compile','test.scg',ok=ok)
        if ok:return self.events()
    def events(self):
        _,div,tr=parse(self.d/'out.mid')
        return div,[(t,e) for track in tr for t,e in track if e[0]==240]
    def test_defaults_and_cli_targets(self):
        for target in ['sc55','sc88','sc8850','yamaha']:
            self.runsc('encode','-target',target,'-o','out.mid','small.pbm')
            _,m=self.events();self.assertEqual(len(m),1)
            self.assertEqual(m[0][1][1],0x43 if target=='yamaha' else 0x41)
            self.assertEqual(len(m[0][1]),56 if target=='yamaha' else 74)
        _,a=self.project('at 0 image "small.pbm"')
        _,b=self.project('target sc55\nat 0 image "small.pbm"')
        self.assertEqual(a,b)
        for bad in ['sc','other']:
            (self.d/'out.mid').write_bytes(b'keep')
            self.runsc('encode','-target',bad,'-o','out.mid','small.pbm',ok=False)
            self.assertEqual((self.d/'out.mid').read_bytes(),b'keep')
    def test_capabilities_and_removed_format(self):
        for body in ['format yamaha','format roland','target sc','target sc55\ntarget yamaha',
                     'target sc55\ndelta on','target yamaha\ndelta on',
                     'target sc55\nat 0 page 1','target yamaha\nat 0 time 3',
                     'target sc8850\npage 1 "small.pbm"',
                     'target sc55\npageanim unused 1-2']:
            (self.d/'out.mid').write_bytes(b'keep')
            self.project(body,ok=False)
            self.assertEqual((self.d/'out.mid').read_bytes(),b'keep')
        _,m=self.project('target sc88\npage 1 "small.pbm"\npageanim show 1-1\nat 0 play show\nat 24 time 3')
        self.assertTrue(any(e[5:8]==b'\x10\x20\x00' for t,e in m))
        self.assertTrue(any(e[5:8]==b'\x10\x20\x01' for t,e in m))
        for target in ['sc55','sc88','yamaha']:
            self.project(f'target {target}\nat 0 image "large.pbm"',ok=False)
    def test_small_frame_unchanged_in_8850(self):
        _,a=self.project('target sc55\ndevice 8\nhold off\nat 0 image "small.pbm"')
        _,b=self.project('target sc8850\ndevice 8\nhold off\nat 0 image "small.pbm"')
        self.assertEqual(a,b)
        # Binary PBM and text also select the legacy path by size.
        for name,data in [('small.p4',b'P4\n16 16\n'+b''.join(sum(int((x,y) in self.small)<<(15-x) for x in range(16)).to_bytes(2,'big') for y in range(16))),
                          ('small.txt',('\n'.join(''.join('#' if (x,y) in self.small else '.' for x in range(16)) for y in range(16))+'\n').encode())]:
            (self.d/name).write_bytes(data)
            _,c=self.project(f'target sc8850\ndevice 8\nhold off\nat 0 image "{name}"')
            self.assertEqual(c,a)
    def test_mixed_images_text_order_and_return_to_fullscreen(self):
        div,m=self.project('target sc8850\nhold off\ndevice 5\n'
            'at 384 image "large.pbm"\nat 240 text "HELLO"\nat 0 image "large.pbm"\n'
            'at 192 image "small.pbm"\nat 500 text "WORLD"\nat 768 image "large.pbm"')
        high=[(t,e) for t,e in m if e[5]==0x20]
        low=[(t,e) for t,e in m if e[5:8]==b'\x10\x01\0']
        text=[(t,e) for t,e in m if e[5:8]==b'\x10\0\0']
        self.assertEqual(len(high),32) # same high image re-sent after legacy image
        self.assertEqual(len(low),1);self.assertEqual(len(text),2)
        self.assertTrue(all(e[2]==4 for t,e in m))
        expected=bytes(int((x,y) in self.large) for y in range(64) for x in range(160))
        self.assertEqual(snapshots(high),[expected,expected])
        self.assertLess(high[15][0],low[0][0]);self.assertLess(low[0][0],text[0][0]);self.assertLess(text[0][0],high[16][0])
    def test_overloaded_mixed_updates_are_serialised(self):
        div,m=self.project('target sc8850\nhold off\nat 0 image "large.pbm"\nat 1 image "small.pbm"\nat 2 text "AFTER"')
        self.assertEqual(len(m),18)
        self.assertEqual(m[-2][1][5:8],b'\x10\x01\0')
        self.assertEqual(m[-1][1][5:8],b'\x10\0\0')
        for (t,e),(next_t,_) in zip(m,m[1:]):
            self.assertGreaterEqual((next_t-t)/(2*div)+1e-9,len(e)*.00032)
    def test_named_animation_mixes_sizes(self):
        (self.d/'frame0.pbm').write_bytes((self.d/'small.pbm').read_bytes())
        (self.d/'frame1.pbm').write_bytes((self.d/'large.pbm').read_bytes())
        _,m=self.project('target sc8850\nhold off\nanimation mixed "frame*.pbm"\nat 0 play mixed fps 1 repeat 2')
        self.assertEqual(sum(e[5]==0x20 for t,e in m),32)
        self.assertEqual(sum(e[5:8]==b'\x10\x01\0' for t,e in m),2)
        self.runsc('encode','-target','sc8850','-fps','1','-o','out.mid','small.pbm','large.pbm','small.pbm')
        _,m=self.events();self.assertEqual(len(m),18)
    def test_hold_interval_tracks_actual_image_mode(self):
        div,m=self.project('target sc8850\nsonglength 3840\nat 0 image "large.pbm"\nat 1920 image "small.pbm"\nat 2200 text "TEXT"')
        high=[(t,e) for t,e in m if e[5]==0x20 and e[6]==15]
        low=[(t,e) for t,e in m if e[5:8]==b'\x10\x01\0']
        self.assertEqual(len(high),3)
        self.assertTrue(all(t/(2*div)<10 for t,e in high))
        self.assertEqual([round(t/(2*div),2) for t,e in low],[10,11.5,13,14.5,16,17.5,19])

if __name__=='__main__':unittest.main(verbosity=2)
