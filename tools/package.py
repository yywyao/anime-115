"""Package portable files from a committed revision."""
import argparse,hashlib,io,json,pathlib,re,subprocess,sys,tarfile,tempfile,time
root=pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root))
from mikan115.distribution_policy import may_distribute_seed

p=argparse.ArgumentParser()
p.add_argument('--output',type=pathlib.Path,required=True)
p.add_argument('--revision',default='HEAD',help='Local candidate commit to archive')
a=p.parse_args()
output=a.output.resolve();output.parent.mkdir(parents=True,exist_ok=True)
if output.is_relative_to(root):raise SystemExit('Write the release outside the active application tree.')
skip={'node_modules','__pycache__','.venv','.git','data','runtime','release','test-results','source-reference',
      'logs','cache','updates','.deps','.pytest_cache','.mypy_cache','.ruff_cache','.idea','.vscode','dist',
      'work','outputs','verification'}
private_suffixes={'.pyc','.log','.key','.pem','.p12','.pfx','.db','.sqlite','.sqlite3'}
try:
    revision=subprocess.check_output(['git','rev-parse','--verify','--end-of-options',a.revision+'^{commit}'],cwd=root,text=True).strip()
except (OSError,subprocess.CalledProcessError) as error:
    raise SystemExit('Package from the Git checkout after committing the production build.') from error

def portable_file(member):
    path=pathlib.PurePosixPath(member.name)
    if not member.isfile() or path.is_absolute() or '..' in path.parts or any(part in skip for part in path.parts):
        return False
    name=path.name.lower()
    if name!='.env.example' and (name=='.env' or name.startswith('.env.')):return False
    if name.startswith('work-run-') and path.suffix=='.json':return False
    if path.parts[0]=='seed' and not may_distribute_seed(path.as_posix()):return False
    return path.suffix.lower() not in private_suffixes and not any(marker in name for marker in ('.sqlite-','.sqlite3-','.db-'))
required=['AGENTS.md','README.md','README.zh-CN.md','CHANGELOG.md','LICENSE','docs/usage.md','docs/release-licensing.md','.env.example','run.py','tools/start.py','mikan115/server.py','mikan115/metadata.py',
          'mikan115/episode_alignment.py','mikan115/notifications.py','mikan115/follow_calendar.py','mikan115/naming_templates.py',
          'mikan115/strm_library.py','mikan115/reconcile.py','mikan115/resource_limits.py','mikan115/media_probe.py','mikan115/subtitles.py',
          'mikan115/diagnostics.py','mikan115/media.py','tests/test_media.py','mikan115/magnet_import.py',
          'mikan115/inventory.py','mikan115/feed_sources.py','mikan115/tracking_catalog.py','mikan115/updater.py',
          'mikan115/supervisor.py','mikan115/library_paths.py','mikan115/library.py','mikan115/batch.py',
          'mikan115/cloud_layout.py','mikan115/mikan_parser.py','templates/index.html',
          'seanime-web/LICENSE','seanime-web/NOTICE.md','seanime-web/Embla-MIT.txt','seanime-web/DEPENDENCY-NOTICES.txt',
          'seanime-web/package-lock.json','seanime-web/src/main.tsx',
          'docs/release-licensing.md','static/provider-logos/tmdb-official.svg',
          'deploy/Dockerfile.alist','deploy/Dockerfile.openlist','deploy/Dockerfile.sonarr',
          'static/provider-logos/bangumi-official.png','compose.yaml','requirements.txt']
manifest={'version':1,'git_revision':revision,'created_at':time.time(),
          'real_115_login_performed':False,'includes_runtime_credentials':False,'files':[]}
with tempfile.TemporaryDirectory(prefix='.anime115-package-',dir=output.parent) as temporary:
    source_path=pathlib.Path(temporary)/'source.tar'
    built=pathlib.Path(temporary)/'package.tar.gz'
    with source_path.open('wb') as raw:
        subprocess.run(['git','archive','--format=tar',revision],cwd=root,stdout=raw,check=True)
    with tarfile.open(source_path,'r') as source:
        files={member.name:member for member in source if portable_file(member)}
        if 'templates/index.html' not in files:raise SystemExit('Required portable file missing: templates/index.html')
        html=source.extractfile(files['templates/index.html']).read().decode('utf-8')
        entries=re.findall(r'(?:src|href)="/(static/seanime/[A-Za-z0-9_./-]+)"',html)
        if not any(path.endswith('.js') for path in entries) or not any(path.endswith('.css') for path in entries):
            raise SystemExit('Missing frontend build entries')
        for path in required+entries:
            if path not in files:raise SystemExit('Required portable file missing: '+path)
        with tarfile.open(built,'w:gz') as archive:
            for name,member in sorted(files.items()):
                content=source.extractfile(member).read()
                info=tarfile.TarInfo('mikan115/'+name)
                info.mode=0o755 if name.endswith('.sh') else 0o644
                info.size=len(content)
                archive.addfile(info,io.BytesIO(content))
                manifest['files'].append({'path':name,'bytes':info.size,'sha256':hashlib.sha256(content).hexdigest()})
    built.replace(output)
checksum=hashlib.sha256(output.read_bytes()).hexdigest()
manifest['archive_sha256']=checksum;manifest['archive_bytes']=output.stat().st_size
output.with_suffix(output.suffix+'.manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf-8')
output.with_suffix(output.suffix+'.sha256').write_text(checksum+'  '+output.name+'\n')
print(json.dumps({'release':str(output),'files':len(files),'bytes':output.stat().st_size,'sha256':checksum}))
