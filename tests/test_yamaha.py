"""Independent Yamaha vectors from the hardware-tested user specification."""
from test_sc8850 import BIN, midi, parse
from pathlib import Path
import subprocess
import tempfile
import unittest

class YamahaTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.d=Path(self.tmp.name)
    def runsc(self,*args,ok=True):
        p=subprocess.run([str(BIN),*map(str,args)],cwd=self.d,capture_output=True,text=True)
        self.assertEqual(p.returncode==0,ok,p.stdout+p.stderr)
        return p
    def image(self,name,points=(),kind='P1'):
        on=set(points)
        if kind=='P1': data=('P1\n16 16\n'+'\n'.join(' '.join(str(int((x,y) in on)) for x in range(16)) for y in range(16))).encode()
        elif kind=='P4': data=b'P4\n16 16\n'+b''.join(sum(int((x,y) in on)<<(15-x) for x in range(16)).to_bytes(2,'big') for y in range(16))
        else:data=('\n'.join(''.join('#' if (x,y) in on else '.' for x in range(16)) for y in range(16))+'\n').encode()
        (self.d/name).write_bytes(data)
    def sysex(self,name='out.mid'):
        _,div,tracks=parse(self.d/name)
        return div,[(t,e) for tr in tracks for t,e in tr if e[0]==240]
    def project(self,settings='',timeline='at 0 image "a.pbm"',duration=192):
        (self.d/'test.scg').write_text('target yamaha\noutput "out.mid"\n'+f'songlength {duration}\n'+settings+'\n'+timeline+'\n')
        self.runsc('compile','test.scg')
    def test_all_pixels_and_bank_boundaries(self):
        # Every individual pixel is independently addressed, including bank edges.
        files=[]
        for y in range(16):
            for x in range(16):
                name=f'p{y:02}_{x:02}.pbm';self.image(name,[(x,y)]);files.append(name)
        self.runsc('encode','-yamaha','-fps','10','-o','out.mid',*files)
        _,msgs=self.sysex();self.assertEqual(len(msgs),256)
        for idx,(_,msg) in enumerate(msgs):
            y,x=divmod(idx,16);raw=bytearray(48)
            bank=0 if x<7 else 1 if x<14 else 2
            local=x-[0,7,14][bank];raw[bank*16+y]=[64,32,16,8,4,2,1][local]
            self.assertEqual(msg,b'\xf0\x43\x10\x4c\x07\0\0'+raw+b'\xf7')
    def test_full_blank_formats_and_smf_length(self):
        points=[(x,y) for y in range(16) for x in range(16)]
        for kind in ['P1','P4','txt']:
            self.image('a.pbm',points,kind);self.image('b.pbm',[],kind)
            self.runsc('encode','-yamaha','-o','out.mid','a.pbm','b.pbm')
            _,m=self.sysex();self.assertEqual(len(m),2)
            self.assertEqual(m[0][1][7:55],b'\x7f'*32+b'\x60'*16)
            self.assertEqual(m[1][1][7:55],bytes(48))
            self.assertIn(b'\xf0\x37\x43\x10\x4c', (self.d/'out.mid').read_bytes())
    def test_hold_default_off_and_replacement(self):
        self.image('a.pbm',[(0,0)]);self.image('b.pbm',[(15,15)])
        self.project(duration=1344,timeline='at 0 image "a.pbm"\nat 384 image "b.pbm"')
        div,m=self.sysex();self.assertEqual([t for t,e in m],[0,288,384,672,960,1248])
        self.assertEqual(m[0][1],m[1][1]);self.assertEqual(m[2][1],m[3][1])
        self.assertNotEqual(m[0][1],m[2][1])
        self.project('hold off',duration=1344);self.assertEqual(len(self.sysex()[1]),1)
        self.runsc('encode','-yamaha','-fps','1','-o','out.mid','a.pbm')
        div,m=self.sysex();self.assertEqual([t/(div*2) for t,e in m],[0])
    def test_device_and_named_animation(self):
        self.image('a.pbm',[(0,0)])
        self.runsc('encode','-yamaha','-device','16','-o','out.mid','a.pbm')
        self.assertEqual(self.sysex()[1][0][1][2],0x1f)
        self.project('device 16\nanimation demo "a.pbm"','at 0 play demo fps 4 loop')
        self.assertEqual(len(self.sysex()[1]),4)
        self.assertTrue(all(e[2]==0x1f for t,e in self.sysex()[1]))
    def test_rejected_combinations_preserve_output(self):
        self.image('a.pbm')
        for opts in [['-delta'],['-target','sc8850'],['-device','17'],['-fps','0']]:
            (self.d/'out.mid').write_bytes(b'sentinel')
            self.runsc('encode',*opts,'-yamaha','-o','out.mid','a.pbm',ok=False)
            self.assertEqual((self.d/'out.mid').read_bytes(),b'sentinel')
        for setting,timeline in [('target other','at 0 image "a.pbm"'),('target sc8850','at 0 image "a.pbm"'),('delta on','at 0 image "a.pbm"'),('device 17','at 0 image "a.pbm"'),('','at 0 time 3'),('','at 0 page 1')]:
            (self.d/'test.scg').write_text('target yamaha\noutput "out.mid"\n'+setting+'\n'+timeline+'\n')
            (self.d/'out.mid').write_bytes(b'sentinel');self.runsc('compile','test.scg',ok=False)
            self.assertEqual((self.d/'out.mid').read_bytes(),b'sentinel')
    def test_roland_default_matches_explicit(self):
        self.image('a.pbm',[(3,8)])
        for fmt,name in [('', 'default.mid'),('target sc55\n','explicit.mid')]:
            (self.d/'test.scg').write_text(fmt+f'output "{name}"\nsonglength 192\nat 0 image "a.pbm"\n')
            self.runsc('compile','test.scg')
        self.assertEqual((self.d/'default.mid').read_bytes(),(self.d/'explicit.mid').read_bytes())
        self.runsc('encode','-o','out.mid','a.pbm')
        self.assertEqual(self.sysex()[1][0][1][1],0x41)
        # Both manufacturer formats must use the same hold schedule.
        schedules=[]
        for target in ['sc55','yamaha']:
            (self.d/'test.scg').write_text(f'target {target}\noutput "out.mid"\nsonglength 1920\nat 0 image "a.pbm"\n')
            self.runsc('compile','test.scg')
            schedules.append([t for t,e in self.sysex()[1]])
        self.assertEqual(schedules[0],list(range(0,1920,288)))
        self.assertEqual(schedules[0],schedules[1])

    def test_text_payload_padding_device_and_truncation(self):
        for text in ['', 'HELLO', 'A'*32, 'B'*35]:
            self.project('device 16',f'at 0 text "{text}"')
            _,m=self.sysex();self.assertEqual(len(m),1)
            self.assertEqual(m[0][1],b'\xf0\x43\x1f\x4c\x06\0\0'+text[:32].ljust(32).encode()+b'\xf7')
            self.assertIn(b'\xf0\x27\x43\x1f\x4c',(self.d/'out.mid').read_bytes())
        (self.d/'test.scg').write_text('target yamaha\noutput "out.mid"\nat 0 text "café"\n')
        (self.d/'out.mid').write_bytes(b'sentinel')
        self.runsc('compile','test.scg',ok=False)
        self.assertEqual((self.d/'out.mid').read_bytes(),b'sentinel')

    def test_text_does_not_cancel_or_restart_bitmap_hold(self):
        self.image('a.pbm',[(0,15),(14,1)])
        self.project(duration=960,timeline='at 0 image "a.pbm"\nat 24 text "HELLO"\nat 120 text "WORLD"')
        _,m=self.sysex();graphics=[(t,e) for t,e in m if e[4]==7]
        text=[(t,e) for t,e in m if e[4]==6]
        self.assertEqual([t for t,e in graphics],[0,288,576,864])
        self.assertTrue(all(e==graphics[0][1] for t,e in graphics))
        self.assertEqual([t for t,e in text],[24,120])
        self.project('hold off',timeline='at 0 image "a.pbm"\nat 24 text "HELLO"')
        self.assertEqual(len(self.sysex()[1]),2)

    def test_merge_and_interleave_tempo(self):
        self.image('a.pbm',[(6,7)])
        source=midi([(0,b'\xff\x51\x03\x07\xa1\x20'),(0,b'\x90\x3c\x40'),
                     (48,b'\x80\x3c\0'),(96,b'\xff\x51\x03\x0f\x42\x40')],division=96,end=480)
        (self.d/'song.mid').write_bytes(source)
        for flags in [[],['-interleave']]:
            self.runsc('encode','-yamaha','-m','song.mid',*flags,'-o','out.mid','a.pbm')
            fmt,div,tr=parse(self.d/'out.mid')
            self.assertEqual(fmt,0 if flags else 1)
            if not flags:self.assertEqual((self.d/'out.mid').read_bytes()[14:14+len(source)-14],source[14:])
            div,m=self.sysex();seconds=lambda t:t/192 if t<=96 else .5+(t-96)/96
            self.assertEqual(len(m),3)
            for (t,e),want in zip(m,[0,1.5,3]):
                self.assertAlmostEqual(seconds(t),want,delta=.011)
        self.project('input "song.mid"',duration=480)
        self.assertEqual(len(self.sysex()[1]),3)
        for (t,e),want in zip(self.sysex()[1],[0,192,336]):
            self.assertLessEqual(abs(t-want),1)

if __name__=='__main__':unittest.main(verbosity=2)
