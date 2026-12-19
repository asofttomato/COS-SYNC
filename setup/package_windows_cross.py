"""Build and sign the Windows x64 installer using Mono and .NET 4.8 references."""
import argparse
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

from signing import KEY, ROOT, open_key, sign_archive


def build(args):
    version=(ROOT/'release.txt').read_text().strip()
    key=open_key(args.key,args.create_key)
    output=args.output.resolve()
    output.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='cos-sync-win-build-') as directory:
        work=Path(directory)
        stage=work/'stage'
        stage.mkdir()
        shutil.copytree(args.runtime,stage/'runtime',ignore=shutil.ignore_patterns('linux','__pycache__','*.pyc'))
        for required in ('python/python.exe','rclone.exe'):
            if not (stage/'runtime'/required).is_file():
                raise SystemExit('缺少 Windows 运行时 '+required)
        shutil.copytree(ROOT/'core',stage/'core',ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
        shutil.copy2(ROOT/'release.txt',stage/'release.txt')
        metadata=work/'version.cs'
        metadata.write_text(f'using System.Reflection;\n[assembly: AssemblyVersion("{version}.0")]\n'
                            f'[assembly: AssemblyFileVersion("{version}.0")]\n[assembly: AssemblyProduct("COS-SYNC")]\n')
        refs=['mscorlib','System','System.Core','System.Xml','System.Drawing','System.Windows.Forms','System.Web.Extensions']
        def compile_exe(target, sources, assemblies, resources):
            flags=['-r:'+str(args.references/(name+'.dll')) for name in refs+assemblies]
            command=[str(args.mono),str(args.mcs),'-nostdlib','-target:winexe','-platform:x64','-optimize+',
                     '-out:'+str(target),'-win32icon:'+str(ROOT/'desktop/app.ico'),*flags,
                     *['-resource:'+str(path)+','+name for path,name in resources],
                     *[str(path) for path in sources],str(metadata)]
            subprocess.run(command,check=True)
        compile_exe(stage/'COS-SYNC.exe',list((ROOT/'desktop').glob('*.cs')),
                    ['System.Xaml','WindowsBase','PresentationCore','PresentationFramework'],
                    [(ROOT/'desktop/Main.xaml','Main.xaml')])
        sources=[ROOT/'setup/Setup.cs']
        resources=[(ROOT/'setup/public.xml','public.xml')]
        compile_exe(stage/'COS-Setup.exe',sources,['System.IO.Compression'],resources)
        unsigned=work/'payload.zip'
        with zipfile.ZipFile(unsigned,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=9) as archive:
            for path in sorted(stage.rglob('*')):
                if path.is_file():
                    archive.write(path,path.relative_to(stage).as_posix())
        signed=work/'COS-SYNC.cosupdate'
        sign_archive(key,unsigned,signed)
        target=output/f'COS-SYNC-{version}-Windows-x64-Setup.exe'
        compile_exe(target,sources,['System.IO.Compression'],resources+[(signed,'payload')])
        subprocess.run([str(args.mono),str(target),'--verify-embedded'],check=True)
        check=work/'verify-extract'
        subprocess.run([str(args.mono),str(target),'--test-extract',str(signed),str(check)],check=True)
        if (check/'Releases'/version/'release.txt').read_text().strip()!=version:
            raise RuntimeError('安装包版本校验失败。')
        print('Windows 安装器签名和解包验证通过：',target)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    for name in ('mono','mcs','references','runtime'):
        parser.add_argument('--'+name,type=Path,required=True)
    parser.add_argument('--key',type=Path,default=KEY)
    parser.add_argument('--output',type=Path,default=ROOT/'work/dist')
    parser.add_argument('--create-key',action='store_true')
    build(parser.parse_args())
