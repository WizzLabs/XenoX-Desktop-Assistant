"""Check release payloads extracted by the native runner."""
import hashlib, platform, subprocess, sys
from pathlib import Path
base=Path(sys.argv[1])
mac=sys.platform=='darwin'
assert platform.machine()==('arm64' if mac else 'x86_64')
res=base/'Contents/Resources' if mac else base/'_internal'
exe=base/'Contents/MacOS/XenoX' if mac else base/'XenoX'
kind=subprocess.check_output(['file',str(exe)],text=True)
assert ('arm64' if mac else 'x86-64') in kind,kind
for path in ['config/xenox.ico','pwa/icon-192.png','pwa/icon-512.png','pwa/index.html','licenses/GPL-3.0.txt','licenses/LGPL-3.0.txt','licenses/DISTRIBUTION.md','licenses/PLATFORM.txt']:
    assert (res/path).read_bytes()==Path(path).read_bytes(),path
if mac:
    import plistlib
    name=plistlib.loads((base/'Contents/Info.plist').read_bytes())['CFBundleIconFile']
    assert (res/name).read_bytes()==next(Path('build').rglob('XenoX.icns')).read_bytes()
else:
    from PIL import Image
    assert Image.open(base/'XenoX.png').convert('RGBA').tobytes()==Image.open('config/xenox.ico').convert('RGBA').tobytes()
print('Verified',kind)

