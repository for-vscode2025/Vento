import subprocess
import sys
import os
import signal
import threading
from pathlib import Path

BASE_DIR = Path(__file__).parent

PROCESSES = []

# Detect correct Python for a specific service
def find_python_for_service(service_name):
    # Check service-specific venv first
    venv_path = BASE_DIR / service_name / ".venv" / "Scripts" / "python.exe"
    if venv_path.exists():
        return str(venv_path)
    
    # Check global venv
    global_venv = BASE_DIR / ".venv" / "Scripts" / "python.exe"
    if global_venv.exists():
        return str(global_venv)
    
    # Check py launcher for 3.12/3.11/3.10
    for version in ["3.12", "3.11", "3.10"]:
        try:
            result = subprocess.run(["py", f"-{version}", "--version"], 
                                    capture_output=True, text=True, timeout=5)
            if result.returncode == 0:
                return f"py -{version}"
        except:
            pass
    
    # Check system python (filter out eski_versiya)
    try:
        result = subprocess.run(["where", "python"], capture_output=True, text=True)
        for line in result.stdout.strip().splitlines():
            if "eski_versiya" not in line.lower():
                return line
    except:
        pass
    
    # Fallback to current python
    return sys.executable

def log_prefix(name, line):
    return f"[{name}] {line.decode('utf-8', errors='replace').rstrip()}"

def run_process(name, script_path, cwd, service_name):
    python_cmd = find_python_for_service(service_name)
    cmd = python_cmd.split() if " " in python_cmd else [python_cmd]
    cmd.append(script_path)
    process = subprocess.Popen(
        cmd,
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        bufsize=0,
        universal_newlines=False
    )
    PROCESSES.append((name, process))
    
    for line in iter(process.stdout.readline, b''):
        print(log_prefix(name, line), flush=True)
    
    process.stdout.close()
    return process.wait()

def shutdown(signum=None, frame=None):
    print("\n[SHUTDOWN] Stopping all services...", flush=True)
    for name, proc in PROCESSES:
        try:
            proc.terminate()
            print(f"[SHUTDOWN] {name} terminated", flush=True)
        except:
            pass
    
    for name, proc in PROCESSES:
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            print(f"[SHUTDOWN] {name} killed", flush=True)
    
    print("[SHUTDOWN] All services stopped", flush=True)
    sys.exit(0)

def main():
    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)
    
    print("=" * 50, flush=True)
    print("Vento & VentoGhost & VentoAPI Launcher", flush=True)
    print("=" * 50, flush=True)
    
    # Ensure VentoAPI .env exists
    ventoapi_env = BASE_DIR / "VentoAPI" / ".env"
    ventoapi_env_example = BASE_DIR / "VentoAPI" / ".env.example"
    if not ventoapi_env.exists() and ventoapi_env_example.exists():
        import shutil
        shutil.copy(ventoapi_env_example, ventoapi_env)
        print("[INFO] VentoAPI/.env created from .env.example", flush=True)
    
    threads = []
    
    # Start Vento
    t = threading.Thread(target=run_process, args=("VENTO", "main.py", BASE_DIR / "Vento", "Vento"))
    t.daemon = True
    t.start()
    threads.append(t)
    
    # Start VentoGhost
    t = threading.Thread(target=run_process, args=("GHOST", "bot.py", BASE_DIR / "VentoGhost", "VentoGhost"))
    t.daemon = True
    t.start()
    threads.append(t)
    
    # Start VentoAPI
    t = threading.Thread(target=run_process, args=("API", "bot.py", BASE_DIR / "VentoAPI", "VentoAPI"))
    t.daemon = True
    t.start()
    threads.append(t)
    
    print("[INFO] All services started. Press Ctrl+C to stop.", flush=True)
    
    try:
        for t in threads:
            t.join()
    except KeyboardInterrupt:
        shutdown()

if __name__ == "__main__":
    main()
