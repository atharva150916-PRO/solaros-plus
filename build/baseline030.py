from pathlib import Path
import sys, tempfile, subprocess, importlib.util
from concurrent.futures import ThreadPoolExecutor

ROOT=Path(__file__).resolve().parents[1]
def load(name):
    spec=importlib.util.spec_from_file_location(name.replace("-","_"),ROOT/"build"/(name+".py"))
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

media=load('rebuild-023-fix1-image')
BASES={
 "amd64":media.Base("SolarOS-Plus-0.2.3-Pro+-amd64.iso",946536448,"8322840732cd146cd497d35fcf85c2d4e541da9c20aa43da9c715d6571194c9e"),
 "arm64":media.Base("SolarOS-Plus-0.2.3-Pro+-arm64.iso",837943296,"d9f97bef58a6e1eeb4becea51a33792b0a7942930dfdf44663d3cc07200442bc")}
def fetch_base(arch):
    cache=ROOT/'base'
    cache.mkdir(exist_ok=True)
    base=BASES[arch]
    url="https://solaros-desktop-guide.cosmic-explorer.chatgpt.site/downloads/"+arch+"/"
    def fetch(name):
        file=cache/name
        if not file.exists():
            with tempfile.TemporaryDirectory(dir=cache) as folder:
                tmp=Path(folder)/name
                subprocess.run(['curl','-fsSL','--retry','3','--max-time','600','--proto','=https',url+name,'-o',tmp],check=True)
                tmp.rename(file)
                print('Received', name,flush=True)
        return file
    dest=cache/base.name
    if not dest.exists():
        manifest=fetch(Path(base.name).stem+'.manifest.txt')
        parts=media.read_parts_manifest(manifest,base)
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(fetch,(part[0] for part in parts)))
        media.reconstruct_base(base,cache,dest)
    media.verify_base(dest,base)
    print('Verified',dest.name,base.sha256,flush=True)

if __name__=='__main__':
    for arch in sys.argv[1:] or BASES:
        fetch_base(arch)
