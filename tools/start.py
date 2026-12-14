"""Start the application and its local managed services."""
from pathlib import Path
import shutil
import subprocess

from configure import configure, selected_storage_backend


root=Path(__file__).resolve().parents[1]
if not shutil.which('docker'):
    raise SystemExit('Docker Compose v2 is required. Install Docker and run this command again.')
subprocess.run(['docker','compose','version'],cwd=root,check=True,stdout=subprocess.DEVNULL)
fresh=not (root/'.env').exists()
configure(root)
marker=root/'runtime'/'.managed-stack'
if fresh:marker.touch()
profiles=['--profile','openlist'] if marker.exists() else []
subprocess.run(['docker','compose',*profiles,'up','-d','--build','--wait','--wait-timeout','240'],cwd=root,check=True)
storage='OpenList' if selected_storage_backend()=='openlist' else 'AList'
print(f'Anime115, {storage} and Sonarr started.')
