# pyright: reportCallIssue=false, reportArgumentType=false, reportOptionalMemberAccess=false
# pyright: reportAttributeAccessIssue=false, reportOptionalSubscript=false, reportOptionalCall=false
import os
import sys
import time
import subprocess
import shutil
import ast
import zipfile
import threading
from datetime import datetime, timedelta
from pathlib import Path

# Configuráveis
STARTUP_GRACE_SECONDS = 2.5
STDERR_READ_TIMEOUT = 1.0

PASTA_BACKUP = "backups_ia"

# Configurações de retenção de backups
DIAS_RETENCAO = 7          # Mantém backups dos últimos 7 dias
MAX_BACKUPS_COMPLETOS = 10 # Mantém no máximo 10 backups completos (ZIP)
MAX_SNAPSHOTS = 50         # Mantém no máximo 50 snapshots individuais (.bak)

HERE = Path(__file__).resolve().parent


def limpar_backups_antigos():
    """Remove backups antigos baseado em idade e quantidade."""
    backup_dir = HERE / PASTA_BACKUP
    if not backup_dir.exists():
        return

    agora = datetime.now()
    cutoff = agora - timedelta(days=DIAS_RETENCAO)

    arquivos = []
    for f in backup_dir.iterdir():
        if f.is_file():
            mtime = datetime.fromtimestamp(f.stat().st_mtime)
            arquivos.append((f.name, f, mtime))

    # Separar por tipo
    zips = [(n, p, m) for n, p, m in arquivos if n.startswith("backup_completo_") and n.endswith(".zip")]
    baks = [(n, p, m) for n, p, m in arquivos if n.endswith(".bak")]
    logs = [(n, p, m) for n, p, m in arquivos if n.startswith("crash_") and n.endswith(".log")]

    removidos = 0

    # 1. Remover por idade (mais antigos que DIAS_RETENCAO)
    for nome, caminho, mtime in zips + baks + logs:
        if mtime < cutoff:
            try:
                caminho.unlink()
                removidos += 1
                print(f"[Limpeza [DEL]] Removido antigo: {nome}")
            except OSError:
                pass

    # 2. Limitar quantidade de backups completos (manter os mais recentes)
    zips_restantes = [(n, p, m) for n, p, m in zips if m >= cutoff]
    zips_restantes.sort(key=lambda x: x[2], reverse=True)
    for nome, caminho, _ in zips_restantes[MAX_BACKUPS_COMPLETOS:]:
        try:
            caminho.unlink()
            removidos += 1
            print(f"[Limpeza [DEL]] Limite ZIP excedido: {nome}")
        except OSError:
            pass

    # 3. Limitar quantidade de snapshots (manter os mais recentes)
    baks_restantes = [(n, p, m) for n, p, m in baks if m >= cutoff]
    baks_restantes.sort(key=lambda x: x[2], reverse=True)
    for nome, caminho, _ in baks_restantes[MAX_SNAPSHOTS:]:
        try:
            caminho.unlink()
            removidos += 1
            print(f"[Limpeza [DEL]] Limite snapshot excedido: {nome}")
        except OSError:
            pass

    if removidos > 0:
        print(f"[Limpeza [DEL]] Total removido: {removidos} arquivo(s)\n")
    else:
        print(f"[Limpeza [DEL]] Nenhum backup antigo para remover.\n")


def criar_backup_geral():
    """Camada 1: Cria um arquivo ZIP de todo o projeto ao abrir o modo dev."""
    backup_dir = HERE / PASTA_BACKUP
    backup_dir.mkdir(exist_ok=True)

    agora = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    nome_zip = backup_dir / f"backup_completo_{agora}.zip"

    print(f"[Segurança [SAFE]] Criando Ponto de Restauração Geral...")
    with zipfile.ZipFile(nome_zip, "w", zipfile.ZIP_DEFLATED) as zipf:
        for root, dirs, files in os.walk(HERE):
            root_path = Path(root)
            # Filtrar dirs in-place
            dirs[:] = [d for d in dirs if d not in DIRS_IGNORADOS]
            for file in files:
                if file.endswith(".zip") or file.endswith(".bak"):
                    continue
                caminho_completo = root_path / file
                try:
                    # Path relativo para o ZIP ficar portável
                    arcname = caminho_completo.relative_to(HERE)
                    zipf.write(caminho_completo, arcname=str(arcname))
                except OSError:
                    pass

    print(f"[Segurança [SAFE]] Ponto de Restauração salvo em: {nome_zip}\n")


# Diretórios a ignorar no mapeamento e backup (nomes exatos, não substrings)
DIRS_IGNORADOS = {
    PASTA_BACKUP,
    ".git",
    "__pycache__",
    "venv",
    "env",
    ".venv",
    ".venv312",
    "temp",
    "whatsapp_session",
    "backups_ia",
}


def _is_ignored(path: Path) -> bool:
    """Verifica se qualquer componente do path está em DIRS_IGNORADOS."""
    return any(part in DIRS_IGNORADOS for part in path.parts)


def mapear_arquivos() -> dict[str, float]:
    """Retorna dict {caminho_relativo_str: mtime} para todos .py do projeto."""
    mtimes = {}
    for py_file in HERE.rglob("*.py"):
        if _is_ignored(py_file):
            continue
        try:
            mtimes[str(py_file.relative_to(HERE))] = py_file.stat().st_mtime
        except OSError:
            pass
    return mtimes


def iniciar_ia() -> subprocess.Popen:
    """Inicia a IA capturando stdout/stderr com line-buffering."""
    return subprocess.Popen(
        [sys.executable, "main.py"],
        cwd=str(HERE),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )


def is_running(process: subprocess.Popen | None) -> bool:
    """Verifica se o processo ainda está rodando (robusto a None/erro)."""
    if process is None:
        return False
    try:
        return process.poll() is None
    except (ProcessLookupError, OSError, ValueError):
        return False


def verificar_sintaxe(arquivos_modificados: list[str]) -> bool:
    """Camada 2: Verifica erros de digitação do Autosave."""
    for arquivo in arquivos_modificados:
        caminho = HERE / arquivo
        try:
            codigo = caminho.read_text(encoding="utf-8")
            ast.parse(codigo, filename=arquivo)
        except SyntaxError as e:
            print(f"\n[Filtro 🚨] Autosave detectou erro em {arquivo} (Linha {e.lineno})")
            print("             -> A IA atual continuará rodando ilesa.\n")
            return False
        except Exception:
            return False
    return True


def criar_snapshot(arquivos_modificados: list[str]) -> dict[str, Path]:
    """Camada 3: Copia o arquivo antes de aplicar a mudança. Retorna dict {original: backup}."""
    backup_dir = HERE / PASTA_BACKUP
    backup_dir.mkdir(exist_ok=True)
    backups_feitos = {}

    for arquivo in arquivos_modificados:
        origem = HERE / arquivo
        if not origem.exists():
            continue
        nome_seguro = arquivo.replace(os.sep, "_").replace(".py", ".bak")
        destino = backup_dir / nome_seguro
        try:
            shutil.copy2(origem, destino)
            backups_feitos[arquivo] = destino
        except OSError as e:
            print(f"[Snapshot [WARN]] Falha ao copiar {arquivo}: {e}")

    return backups_feitos


def restaurar_snapshot(backups_feitos: dict[str, Path]) -> bool:
    """Camada 5: Desfaz a alteração caso o sistema quebre. Retorna True se restaurou pelo menos 1."""
    restaurados = 0
    for arquivo_original, arquivo_backup in backups_feitos.items():
        if not arquivo_backup.exists():
            print(f"[Rollback [WARN]] Backup não encontrado para {arquivo_original}")
            continue
        try:
            shutil.copy2(arquivo_backup, HERE / arquivo_original)
            restaurados += 1
            print(f"[Rollback ⏪] Arquivo {arquivo_original} restaurado para a versão funcional.")
        except OSError as e:
            print(f"[Rollback [ERR]] Falha ao restaurar {arquivo_original}: {e}")
    return restaurados > 0


# Verifica se deve pular backup (para rodar via comando direto)
SKIP_BACKUP = os.environ.get("SKIP_BACKUP") == "1" or os.environ.get("DEV_MODE_NO_BACKUP") == "1"


def _ler_stderr_seguro(processo: subprocess.Popen | None) -> str:
    """Lê stderr do processo sem bloquear indefinidamente."""
    if processo is None or processo.stderr is None:
        return "Erro desconhecido (sem stderr)."
    try:
        if os.name == "nt":
            # Windows: read com timeout via thread
            resultado = {"data": ""}
            def _read():
                try:
                    resultado["data"] = processo.stderr.read()
                except Exception:
                    pass
            t = threading.Thread(target=_read, daemon=True)
            t.start()
            t.join(timeout=STDERR_READ_TIMEOUT)
            return resultado["data"] or "Processo finalizou sem stderr capturado."
        else:
            # Unix: select com timeout
            import select
            ready, _, _ = select.select([processo.stderr], [], [], STDERR_READ_TIMEOUT)
            if ready:
                return processo.stderr.read()
            return "Timeout lendo stderr."
    except Exception as e:
        return f"Falha ao ler stderr: {e}"


def _start_output_readers(processo: subprocess.Popen, prefix: str = "") -> None:
    """Start background threads to continuously read stdout/stderr and prevent pipe blocking."""
    def _read_stream(stream, name):
        try:
            for line in iter(stream.readline, ''):
                if line:
                    print(f"{prefix}[{name}] {line.rstrip()}")
        except Exception:
            pass

    if processo.stdout:
        t = threading.Thread(target=_read_stream, args=(processo.stdout, "OUT"), daemon=True)
        t.start()
    if processo.stderr:
        t = threading.Thread(target=_read_stream, args=(processo.stderr, "ERR"), daemon=True)
        t.start()


def _nome_crash_log() -> Path:
    """Gera nome único para log de crash com timestamp."""
    return HERE / PASTA_BACKUP / f"crash_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log"


print("=========================================================")
print(" [START] MODO DEV BLINDADO [COM COLETA DE CRASH LOGS]")
print(" 1. Ponto de Restauração Inicial")
print(" 2. Proteção Anti-Autosave")
print(" 3. Auto'-Rollback em caso de falha fatal (Crash)")
print(" 4. Log de Erros salvo automaticamente (único por crash)")
print(" 5. Limpeza automática de backups antigos")
print("=========================================================\n")

# Limpeza de backups antigos (roda antes de criar novos)
limpar_backups_antigos()

print("[Segurança [SAFE]] Criando Ponto de Restauração Geral (ZIP completo)...")
criar_backup_geral()

# Inicia a IA automaticamente na abertura
print("[DevMode [START]] Iniciando IA...")
processo = iniciar_ia()
# Start background threads to read stdout/stderr and prevent pipe blocking
_start_output_readers(processo, "[IA]")
arquivos_anteriores = mapear_arquivos()

try:
    while True:
        time.sleep(1)
        arquivos_atuais = mapear_arquivos()
        modificados = [
            f for f in arquivos_atuais if arquivos_atuais[f] != arquivos_anteriores.get(f)
        ]

        if modificados:
            if verificar_sintaxe(modificados):
                # Só reinicia se a IA estiver rodando
                if not is_running(processo):
                    print(f"\n[DevMode [PAUSE]] IA não está rodando — alteração em {modificados[0]} salva, mas não reiniciando.")
                    arquivos_anteriores = mapear_arquivos()
                    continue

                backups = criar_snapshot(modificados)
                print(f"\n[DevMode [RESTART]] Alteração em {modificados[0]} aprovada. Reiniciando a IA...")

                # Kill seguro: SIGTERM primeiro, depois SIGKILL se necessário
                if is_running(processo):
                    try:
                        processo.terminate()
                        processo.wait(timeout=3)
                    except (subprocess.TimeoutExpired, ProcessLookupError, OSError):
                        try:
                            processo.kill()
                            processo.wait(timeout=1)
                        except Exception:
                            pass

                processo = iniciar_ia()
                _start_output_readers(processo, "[IA]")

                # Camada 4: Teste de Sobrevivência
                time.sleep(STARTUP_GRACE_SECONDS)

                if processo.poll() is not None:
                    # O processo morreu. Captura erro sem bloquear.
                    erro = _ler_stderr_seguro(processo)
                    caminho_log = _nome_crash_log()

                    try:
                        caminho_log.write_text(
                            f"Crash em: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n{erro}",
                            encoding="utf-8"
                        )
                    except OSError:
                        pass

                    print("\n[CRASH DETECTADO [CRASH]] O código novo fez a IA fechar sozinha!")
                    print(f"[Log [LOG]] Erro detalhado salvo em: {caminho_log}")
                    print("[Emergência 🚨] Iniciando protocolo de reversão...")

                    if restaurar_snapshot(backups):
                        print("[DevMode [RESTART]] Ressuscitando a IA com o código antigo...\n")
                        processo = iniciar_ia()
                        _start_output_readers(processo, "[IA]")
                    else:
                        print("[DevMode [ERR]] Falha no rollback — verifique backups manualmente.")
                        processo = None
                else:
                    print("[Sucesso [OK]] IA reiniciada e estável com o novo código!\n")

            # Atualiza o mapa de arquivos independentemente do resultado
            arquivos_anteriores = mapear_arquivos()

except KeyboardInterrupt:
    if is_running(processo):
        try:
            processo.terminate()
            processo.wait(timeout=2)
        except subprocess.TimeoutExpired:
            try:
                processo.kill()
                processo.wait(timeout=1)
            except Exception:
                pass
    print("\n[DevMode] Sistema encerrado de forma segura.")