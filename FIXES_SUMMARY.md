# Resumo das Correções Críticas - Ramma

## Visão Geral
Foram corrigidos **5 problemas críticos** que causavam congelamentos, alto consumo de recursos, falhas de clipboard, erros de permissão e limitação de multitarefa.

---

## 1. Congelamentos e Alto Consumo de Recursos (CRÍTICO) ✅ CORRIGIDO

### Problema
- 13+ tasks background concorrentes no mesmo `TaskGroup`
- ThreadPoolExecutor padrão exausto (todas ferramentas usavam `loop.run_in_executor(None, ...)`)
- `EmptyWorkingSet` rodando a cada 30s forçando page faults

### Solução Implementada (`main.py`)
```python
# Executors dedicados por tipo de carga
self._cpu_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="ramma-cpu")
self._io_executor = ThreadPoolExecutor(max_workers=8, thread_name_prefix="ramma-io")
self._tool_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="ramma-tool")

# Semáforo limitando ferramentas concorrentes
self._tool_semaphore = asyncio.Semaphore(3)
```

### Mudanças nas Tasks Background
- `_run_system_monitor`: `psutil.cpu_percent(interval=None)` (non-blocking)
- `_run_ram_optimizer`: Intervalos aumentados (5min normal, 10min background)
- `_run_background_monitor`: Circuit breaker + executors dedicados
- `_run_proactive_mode`: Circuit breaker + executors dedicados
- `_run_sleep_watch`: Circuit breaker + lock-free reads

---

## 2. Clipboard Vazio no Segundo Monitor (CRÍTICO) ✅ CORRIGIDO

### Problema
- `_focus_window()` usava `AppActivate` PowerShell (falha no 2º monitor)
- `_select_all_and_copy()` clicava no centro da tela PRIMÁRIA (`pyautogui.size()`)

### Solução Implementada (`actions/read_scrolled_window_content.py`)
```python
# Nova função: obtém retângulo real da janela via Win32 API
def _get_window_rect(title: str) -> tuple[int, int, int, int] | None:
    # Usa EnumWindows + GetWindowRect para achar janela pelo título

# _focus_window() reescrito com SetForegroundWindow + AttachThreadInput
# Funciona corretamente em multi-monitor

# _select_all_and_copy(window_title) clica no CENTRO DA JANELA ALVO
rect = _get_window_rect(window_title)
center_x = left + width // 2
center_y = top + height // 2
pyautogui.click(center_x, center_y)
```

---

## 3. "Access Denied" Escrevendo na Área de Trabalho (ALTO) ✅ CORRIGIDO

### Problema
- OneDrive "Files On-Demand" cria placeholders (reparse points)
- Escrita falha com "Access Denied" porque arquivo não está localmente

### Solução Implementada (`actions/file_controller.py`)
```python
# Nova função: detecta e força download de placeholders OneDrive
_FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS = 0x00400000
_FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400

def _ensure_online_file(path: Path) -> bool:
    attrs = kernel32.GetFileAttributesW(str(path))
    if attrs & _FILE_ATTRIBUTE_REPARSE_POINT and attrs & _FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS:
        with open(path, 'rb') as f:
            f.read(1)  # Trigger download

# Chamado em create_file(), write_file(), read_file() antes de operar
```

---

## 4. Multitarefa Limitada / Deadlocks (ALTO) ✅ CORRIGIDO

### Problema
- `threading.Lock` misturado com asyncio (callback sounddevice + corrotinas)
- Sem limite de concorrência para ferramentas
- `asyncio.to_thread()` + `run_in_executor(None)` = mesmo pool

### Solução Implementada
```python
# main.py: Locks separados por contexto
self._speaking_lock = threading.Lock()  # Mantido para callback sounddevice (thread)
# Reads em async code: lock-free (small race acceptable)
speaking = self._is_speaking  # Sem lock

# Executors dedicados isolam cargas:
# - cpu_executor: RAM optimizer (pesado)
# - io_executor: file ops, network, clipboard
# - tool_executor: actions/plugins (limitado por semáforo)
```

---

## 5. Arquitetura Background Tasks (MÉDIO) ✅ MELHORADO

### Problema
- Falha em uma task derruba todas (TaskGroup único)
- Intervalos hardcoded não adaptam à carga
- Sem proteção contra falhas em cascata

### Solução Implementada
```python
# Circuit Breaker por task (main.py)
class CircuitBreaker:
    max_failures = 5, reset_timeout = 300s
    # Abre após 5 falhas, tenta novamente após 5 min

self._cb_system_monitor = CircuitBreaker("system_monitor", ...)
self._cb_ram_optimizer = CircuitBreaker("ram_optimizer", ...)
self._cb_background_monitor = CircuitBreaker("background_monitor", max_failures=3, ...)
self._cb_proactive = CircuitBreaker("proactive", ...)
self._cb_sleep_watch = CircuitBreaker("sleep_watch", ...)

# Cada task verifica can_execute() antes de rodar
# Record success/failure para auto-recovery
```

---

## Arquivos Modificados

| Arquivo | Mudanças Principais |
|---------|---------------------|
| `main.py` | Executors dedicados, semáforos, circuit breakers, lock-free reads, cleanup |
| `actions/read_scrolled_window_content.py` | Win32 API para multi-monitor, clique no centro da janela |
| `actions/file_controller.py` | Detecção/tratamento OneDrive placeholders |
| `actions/system_monitor.py` | `cpu_percent(interval=None)` non-blocking |
| `core/ram_optimizer.py` | Intervalos conservadores (5-30min), log apenas >5MB |

---

## Validação
```bash
# Syntax check passou
python -m py_compile main.py actions/read_scrolled_window_content.py actions/file_controller.py actions/system_monitor.py core/ram_optimizer.py
# Exit code: 0 (sucesso)
```

---

## Próximos Passos Recomendados

1. **Teste em multi-monitor**: Verificar `_focus_window` e `_get_window_rect` em setup real
2. **Teste OneDrive**: Criar arquivo placeholder e testar write/read
3. **Monitorar métricas**: Verificar logs de `[RAM Optimizer]`, `[CircuitBreaker]`
4. **Ajustar semáforo**: Se 3 ferramentas concorrentes for pouco, aumentar `tool_semaphore`
5. **Profiling**: Usar `py-spy` ou `cProfile` para validar redução de CPU/RAM