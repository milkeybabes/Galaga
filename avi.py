"""Dependency-free, uncompressed native-resolution AVI capture (video only)."""
import atexit
import struct


def chunk(tag, data):
    return tag + struct.pack('<I',len(data)) + data + (b'\0' if len(data)&1 else b'')


def listing(kind, data):
    return chunk(b'LIST', kind + data)


class AVI:
    # Galaga: 2000/33 Hz. Use classic AVI, stop before the 2 GiB boundary.
    def __init__(self, path, width=224, height=288):
        self.path, self.w, self.h = path,width,height
        self.stride = (width*3+3)&~3
        self.size = self.stride*height
        self.entries = []
        self.f = open(path,'wb')
        self.f.write(b'RIFF\0\0\0\0AVI ')
        self.f.write(self.header(0))
        self.listpos = self.f.tell()
        self.f.write(b'LIST\0\0\0\0movi')
        self.base = self.f.tell()-4
        atexit.register(self.close)

    def header(self,n):
        avih = struct.pack('<14I',16500, (self.size*2000+32)//33,0,0x10,n,0,1,self.size,self.w,self.h,0,0,0,0)
        strh = struct.pack('<4s4sIHH8I4h',b'vids',b'DIB ',0,0,0,0,33,2000,0,n,self.size,0xffffffff,0,0,0,self.w,self.h)
        strf = struct.pack('<IiiHHIIiiII',40,self.w,self.h,1,24,0,self.size,0,0,0,0)
        return listing(b'hdrl',chunk(b'avih',avih)+listing(b'strl',chunk(b'strh',strh)+chunk(b'strf',strf)))

    def add(self, rgb):
        """Input: RGB bytes, top-down. AVI DIB stores BGR bottom-up."""
        if not self.f: return False
        if len(rgb)!=self.w*self.h*3: raise ValueError('Invalid frame size')
        if self.f.tell()+self.size+16*(len(self.entries)+1)+16 >= 2_000_000_000:
            self.close(); return False
        # Convert channel order with extended slices, then reverse row order.
        bgr=bytearray(len(rgb)); bgr[0::3]=rgb[2::3]; bgr[1::3]=rgb[1::3]; bgr[2::3]=rgb[0::3]
        row=self.w*3; padding=b'\0'*(self.stride-row)
        data=b''.join(bgr[i:i+row]+padding for i in range((self.h-1)*row,-1,-row))
        self.entries.append((self.f.tell()-self.base,len(data)))
        self.f.write(chunk(b'00db',data)); return True

    def close(self):
        if not self.f: return
        f=self.f; end=f.tell()
        f.seek(self.listpos+4); f.write(struct.pack('<I',end-self.listpos-8)); f.seek(end)
        idx=b''.join(struct.pack('<4sIII',b'00db',0x10,o,n) for o,n in self.entries)
        f.write(chunk(b'idx1',idx)); end=f.tell()
        f.seek(4); f.write(struct.pack('<I',end-8)); f.seek(12); f.write(self.header(len(self.entries)))
        f.close(); self.f=None; atexit.unregister(self.close)
        print(f'AVI saved: {self.path} ({len(self.entries)} frames)')
