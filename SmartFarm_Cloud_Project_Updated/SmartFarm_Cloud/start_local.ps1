if (!(Test-Path .env)) { Copy-Item .env.example .env; Write-Host 'Created .env. Edit CAMERA_TOKEN before starting.'; exit 1 }
if (!(Test-Path .venv)) { py -3.11 -m venv .venv }
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
