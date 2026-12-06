# Análise Crítica do Sistema Ramma - Falhas Identificadas e Soluções

## Resumo Executivo

O sistema Ramma apresenta **5 problemas críticos** inter-relacionados que causam congelamentos, alto consumo de recursos, falhas de clipboard, erros de permissão e limitação de multitarefa.

---

## 1. CONGELAMENTOS E ALTO CONSUMO DE RECURSOS (CRÍTICO)

### Causa Raiz
**Exaustão do ThreadPoolExecutor padrão** + **Muitas tarefas background concorrentes** no mesmo `TaskGroup`.

Em `main.py:2904-2915`, o `TaskGroup` executa simultaneamente:
- `_watch_reconnect()` - monitora reconexões
- `_watch_stall()` - watchdog de 30s
- `_send_realtime()` - envia áudio
- `_listen_audio()` - callback de microfone (thread separada)
- `_receive_audio()` - recebe do Gemini
- `_play_audio()` - reproduz áudio
- `_run_system_monitor()` - a cada 30s/120s
- `_run_ram_optimizer()` - a cada 30s/60s/300s
- `_run_background_monitor()` - a cada 30min/2h
- `_run_proactive_mode()` - a cada 2min/10min
- `_run_sleep_watch()` - a cada 5s/30s
- `_relay_phone_audio()` - polling contínuo
- `_process_dashboard_commands()` - polling contínuo

**Total: 13+ tasks concorrentes** + execução de ferramentas via `loop.run_in_executor(None, ...)` que usa o **ThreadPoolExecutor padrão** (workers = CPU count × 5, tipicamente 32-64).

Quando múltiplas ferramentas são chamadas simultaneamente (ex: proactive + system_monitor + user request), elas entram na fila do thread pool, bloqueando o loop de eventos.

### Evidência no Código
```python
# main.py:1658-1660 - TODAS as actions usam o MESMO executor padrão
r = await loop.run_in_executor(
    None, lambda: self._action_registry.run(name, args, _ctx)
)
```

### Solução
1. **Criar executors dedicados** por categoria de tarefa
2. **Limitar concorrência** com semáforos
3. **Separar tarefas CPU-bound** de I/O-bound
4. **Adicionar backpressure** nas filas

---

## 2. CLIPBOARD VAZIO NO SEGUNDO MONITOR (CRÍTICO)

### Causa Raiz
Duas falhas em `actions/read_scrolled_window_content.py`:

#### Falha 1: `_focus_window()` usa `AppActivate` do PowerShell
```python
# Linha 37-43: AppActivate NÃO funciona confiavelmente no segundo monitor
script = f'(New-Object -ComObject WScript.Shell).AppActivate("{title}")'
```
O `AppActivate` só funciona se a janela estiver no **mesmo monitor virtual** ou for a janela ativa recente. No Windows 10/11 com múltiplos monitores, falha silenciosamente.

#### Falha 2: `_select_all_and_copy()` clica no CENTRO DA TELA PRIMÁRIA
```python
# Linha 55-56: SEMPRE clica no monitor principal!
screen_size = pyautogui.size()
pyautogui.click(screen_size.width / 2, screen_size.height / 2)
```
`pyautogui.size()` retorna a resolução do **monitor primário**. Se a janela alvo está no segundo monitor, o clique ocorre no lugar errado.

### Solução
1. Usar `pygetwindow` ou `win32gui` para obter posição real da janela
2. Clicar no centro da **janela alvo**, não da tela
3. Adicionar fallback com `SetForegroundWindow` via `ctypes`

---

## 3. "ACCESS DENIED" ESCREVENDO NA ÁREA DE TRABALHO (ALTO)

### Causa Raiz
Em `actions/file_controller.py`, a função `_get_desktop()` (linhas 110-145) tenta múltiplos caminhos mas `_is_safe_path()` (linhas 99-108) só permite caminhos sob `Path.home()`.

**Problema**: OneDrive redireciona a Área de Trabalho para:
- `C:\Users\user\OneDrive\Área de Trabalho` (PT-BR)
- `C:\Users\user\OneDrive\Desktop` (EN)

Mas se o OneDrive não estiver sincronizado, ou houver **arquivos "somente online" (placeholders)**, a escrita falha com "Access Denied" mesmo o caminho estando correto.

**Evidência**: Linha 120-142 tenta ler do Registro do Windows, mas não verifica se o OneDrive está "ativo" para aquele arquivo.

### Solução
1. Verificar atributo `FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS` (arquivos placeholder do OneDrive)
2. Forçar download do arquivo antes de escrever
3. Usar `win32file` com `FILE_FLAG_OPEN_REPARSE_POINT` para bypass

---

## 4. MULTITAREFA LIMITADA / DEADLOCKS (ALTO)

### Causa Raiz 1: `threading.Lock` misturado com `asyncio`
```python
# main.py:736 - Lock de threading
self._speaking_lock = threading.Lock()

# main.py:1762-1763 - Usado em callback de áudio (thread do sounddevice)
with self._speaking_lock:
    jarvis_speaking = self._is_speaking
```
O callback do `sounddevice` roda em **thread separada** e adquire o lock. Se uma corrotina async também tentar adquirir (via `run_in_executor`), há **contensão cross-thread**.

### Causa Raiz 2: Sem limite de concorrência para ferramentas
```python
# main.py:1658-1661 - Sem semáforo, execução paralela ilimitada
r = await loop.run_in_executor(
    None, lambda: self._action_registry.run(name, args, _ctx)
)
```
Múltiplas chamadas de ferramenta simultâneas (proactive + user + monitor) competem pelo mesmo thread pool.

### Causa Raiz 3: `asyncio.to_thread()` vs `run_in_executor()` misturados
- `asyncio.to_thread()` (Python 3.9+) usa executor padrão
- `loop.run_in_executor(None, ...)` usa executor padrão
- **São o mesmo pool** - sem isolamento

### Solução
1. Substituir `threading.Lock` por `asyncio.Lock` onde possível
2. Criar executors dedicados: `cpu_executor`, `io_executor`, `tool_executor`
3. Adicionar `asyncio.Semaphore` para limitar ferramentas concorrentes
4. Usar `asyncio.Queue` com backpressure para comandos dashboard/phone

---

## 5. ARQUITETURA DE BACKGROUND TASKS PROBLEMÁTICA (MÉDIO)

### Problemas
1. **Todas tasks no mesmo TaskGroup** - falha em uma derruba todas
2. **Intervalos hardcoded** - não adaptam à carga real
3. **RAM Optimizer roda `EmptyWorkingSet`** a cada 30s em idle - **degrada performance** (força page faults)
4. **System Monitor usa `psutil.cpu_percent(interval=0.2)`** - **bloqueia 200ms** a cada check

### Solução
1. Separar em TaskGroups independentes com supervisão
2. Usar `psutil.cpu_percent(interval=None)` (non-blocking)
3. Aumentar intervalo do RAM Optimizer para 5min+ (Windows gerencia memória sozinho)
4. Adicionar circuit breaker para tasks que falham repetidamente

---

## PLANO DE CORREÇÃO PRIORIZADO

### Fase 1 - Crítico (Parar congelamentos)
1. ✅ Criar executors dedicados + semáforos de concorrência
2. ✅ Corrigir clipboard no segundo monitor
3. ✅ Corrigir Access Denied no Desktop/OneDrive

### Fase 2 - Alto (Estabilidade)
4. ✅ Substituir threading.Lock por asyncio.Lock
5. ✅ Separar TaskGroups com supervisão independente
6. ✅ Otimizar System Monitor (non-blocking)

### Fase 3 - Médio (Performance)
7. ✅ Ajustar RAM Optimizer (menos agressivo)
8. ✅ Adicionar circuit breakers
9. ✅ Backpressure nas filas dashboard/phone

---

## ARQUIVOS A MODIFICAR

| Arquivo | Problema | Prioridade |
|---------|----------|------------|
| `main.py` | TaskGroup, executors, locks, background tasks | CRÍTICO |
| `actions/read_scrolled_window_content.py` | Clipboard/segundo monitor | CRÍTICO |
| `actions/file_controller.py` | Access Denied OneDrive | ALTO |
| `core/ram_optimizer.py` | EmptyWorkingSet excessivo | MÉDIO |
| `actions/system_monitor.py` | psutil blocking call | MÉDIO |
| `actions/proactive.py` | Concorrência com user requests | MÉDIO |