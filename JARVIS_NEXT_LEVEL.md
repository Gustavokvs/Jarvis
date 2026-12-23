# Ramma → Jarvis: Próximos Níveis de Implementação

> Baseado no Mark LVI atual — já tens: avatar 3D com lip-sync, STT/TTS multi-provider, controle total do PC, memória persistente, plugins, dashboard remoto, wake word, undo, confirmação irreversível.

---

## 🎯 NÍVEL 1: "Jarvis me ouve *agora*" — Interrupção Real por Voz (Barge-in)

**O que falta:** Hoje o assistant fala e tu esperas. Jarvis de verdade para no meio da frase quando tu falas.

### Implementação
```python
# core/barge_in.py — novo módulo
class BargeInDetector:
    """
    Roda em thread separada, monitora microfone ENQUANTO TTS toca.
    Se detecta fala do usuário (VAD + energy threshold), emite evento
    para main.py cortar o TTS e processar a interrupção.
    """
    def __init__(self, input_device, sample_rate=16000):
        self.stream = sd.InputStream(
            device=input_device,
            samplerate=sample_rate,
            channels=1,
            callback=self._audio_callback,
            blocksize=512
        )
        self.vad = webrtcvad.Vad(3)  # agressivo
        self.speech_frames = 0
        self.silence_frames = 0
        self.triggered = threading.Event()
    
    def _audio_callback(self, indata, frames, time, status):
        # VAD frame a frame (10ms @ 16kHz = 160 samples)
        is_speech = self.vad.is_speech(indata.tobytes(), 16000)
        if is_speech:
            self.speech_frames += 1
            self.silence_frames = 0
            if self.speech_frames >= 3:  # 30ms de fala contínua
                self.triggered.set()
        else:
            self.silence_frames += 1
            if self.silence_frames > 10:
                self.speech_frames = 0
```

**Integração no `main.py`:**
```python
# No loop de TTS, antes de cada chunk de áudio:
if barge_in.triggered.is_set():
    player.stop()  # corta TTS imediatamente
    barge_in.triggered.clear()
    # processa a fala do usuário como novo turn
    break
```

**Dependência:** `webrtcvad` (leve, C, roda em CPU).

---

## 🎯 NÍVEL 2: "Jarvis sabe de tudo" — RAG Local + Indexação Total

**O que falta:** Memória atual é key-value. Jarvis precisa *ler* teus PDFs, códigos, notas, emails, docs — e responder com citação.

### Arquitetura
```
┌─────────────────────────────────────────────────────────────┐
│                    SEMANTIC MEMORY LAYER                      │
├─────────────────────────────────────────────────────────────┤
│  Ingestão (background)          │  Consulta (tempo real)     │
│  ─────────────────────          │  ────────────────────      │
│  • Watch folders (Downloads,    │  • Embedding da query      │
│    Documents, Obsidian, Code)   │  • Busca vetorial (FAISS/  │
│  • Chunking inteligente         │    Chroma/ LanceDB)        │
│  • Embedding (BGE-M3 local,     │  • Re-rank (cross-encoder) │
│    50+ línguas)                 │  • Contexto + citações     │
│  • Metadados: path, mtime,      │  • Resposta grounded       │
│    tipo, linguagem              │                              │
└─────────────────────────────────────────────────────────────┘
```

### Plugin: `plugins/local_rag.py`
```python
PLUGIN = {
    "name": "local_rag",
    "description": "Busca semântica em arquivos locais com citações",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "query": {"type": "STRING"},
            "folders": {"type": "ARRAY", "items": {"type": "STRING"}},
            "file_types": {"type": "ARRAY", "items": {"type": "STRING"}},
            "max_results": {"type": "INTEGER", "default": 5}
        },
        "required": ["query"]
    }
}

# Handler usa sentence-transformers (BGE-M3) + FAISS local
# Indexação incremental via watchdog (só re-indexa o que mudou)
```

**Vantagem:** 100% offline, privado, rápido. BGE-M3 roda em CPU (~200ms/query).

---

## 🎯 NÍVEL 3: "Jarvis executa missões" — Agent Mode Autônomo

**O que falta:** Hoje: 1 comando → 1 ação. Jarvis: "Organiza minha vida digital" → planeja + executa multi-passos com checkpoints.

### `plugins/autonomous_agent.py`
```python
PLUGIN = {
    "name": "autonomous_agent",
    "description": "Executa objetivos complexos multi-etapa com planejamento e checkpoints",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "objective": {"type": "STRING"},
            "max_steps": {"type": "INTEGER", "default": 20},
            "require_confirmation": {"type": "BOOLEAN", "default": True},
            "checkpoint_interval": {"type": "INTEGER", "default": 3}
        },
        "required": ["objective"]
    }
}

class AutonomousAgent:
    def __init__(self, llm_client, tool_registry, memory):
        self.llm = llm_client
        self.tools = tool_registry
        self.memory = memory
        self.checkpoints = []
    
    async def run(self, objective):
        # 1. PLANEJAMENTO: LLM quebra em steps atômicos
        plan = await self.llm.plan(objective, self.tools.available())
        
        # 2. EXECUÇÃO com checkpoint a cada N steps
        for i, step in enumerate(plan.steps):
            result = await self.execute_step(step)
            self.checkpoints.append(Checkpoint(step, result, snapshot()))
            
            if i % checkpoint_interval == 0:
                # Pergunta ao usuário se continua (se require_confirmation)
                await self.confirm_continue()
        
        # 3. RESUMO FINAL
        return self.summarize()
```

**Ferramentas que o agente precisa:**
- `file_controller` (já tem)
- `browser_control` (já tem)  
- `code_helper` / `dev_agent` (já tem)
- `web_search` (já tem)
- **Novo:** `shell_exec` (sandboxed), `api_caller` (REST/GraphQL)

---

## 🎯 NÍVEL 4: "Jarvis vê minha casa" — Home Assistant + Câmeras + Sensores

**O que falta:** Integração real com automação residencial.

### `plugins/home_jarvis.py`
```python
PLUGIN = {
    "name": "home_jarvis",
    "description": "Controle total da casa via Home Assistant / MQTT / Matter",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "enum": [
                "get_state", "set_state", "call_service", 
                "camera_snapshot", "camera_stream", "automation_trigger"
            ]},
            "entity_id": {"type": "STRING"},
            "value": {"type": "STRING"},
            "camera_entity": {"type": "STRING"}
        },
        "required": ["action"]
    }
}

# Features:
# - "Jarvis, mostra a câmera da frente" → HUD exibe stream RTSP/WebRTC
# - "Se movimento na garagem depois das 22h, me acorda" → automation
# - "Qual a temperatura do quarto?" → sensor
# - "Liga o modo cinema" → scene
# - Detecção de pessoa/veículo/pacote via Frigate/ONVIF
```

**Hardware sugerido:**
- Home Assistant (RPi / mini PC)
- Câmeras ONVIF / RTSP + Frigate (detecção local, zero nuvem)
- Sensores Zigbee/Matter (temperatura, presença, abertura, energia)
- TTS nos speakers da casa (Snapcast / MPD)

---

## 🎯 NÍVEL 5: "Jarvis me conhece" — Perfilamento Contínuo + Proatividade Real

**O que falta:** Proativo atual é baseado em tempo. Jarvis aprende *padrões* e age *antes* de tu pedir.

### `core/behavioral_engine.py`
```python
class BehavioralEngine:
    """
    Aprende rotinas, preferências, contextos — e sugere/age proativamente.
    """
    def __init__(self, memory, config):
        self.patterns = PatternMiner(memory.long_term)
        self.predictor = RoutinePredictor()
        self.context = ContextBuilder()  # hora, local, apps abertos, agenda
    
    def on_user_action(self, action, context):
        """Chamado a CADA ação do usuário (via hook no action_loader)."""
        self.patterns.record(action, context)
    
    def get_proactive_suggestions(self):
        now = self.context.now()
        predictions = self.predictor.predict(now, self.context.current())
        
        suggestions = []
        for pred in predictions:
            if pred.confidence > 0.75:
                suggestions.append(ProactiveAction(
                    trigger=pred.trigger,
                    action=pred.suggested_action,
                    reasoning=pred.reasoning,
                    confidence=pred.confidence
                ))
        return suggestions

# Exemplos do que ele aprende sozinho:
# - "Todo dia 8:30 abre VS Code + Chrome + Spotify" → sugere "preparar bancada"
# - "Toda 6a feira 18h pede pizza no iFood" → "quer o de sempre?"
# - "Quando CPU > 80% compila, tu abre htop" → avisa antes de travar
# - "Lê emails 9h e 14h" → resume só os importantes nesses horários
```

---

## 🎯 NÍVEL 6: "Jarvis no meu bolso" — Mobile App Nativo (não só web dashboard)

**O que falta:** Dashboard web é bom, mas app nativo = push notifications, widgets, shortcuts, background audio, Siri/Google Assistant integration.

### Stack sugerida (React Native / Expo)
```typescript
// App structure
app/
├── (tabs)/
│   ├── index.tsx          // HUD status + avatar mini
│   ├── chat.tsx           // Histórico + input voz/texto
│   ├── devices.tsx        // Câmeras, sensores, PC status
│   ├── automations.tsx    // Rotinas, triggers, logs
│   └── settings.tsx
├── components/
│   ├── AvatarView.tsx     // Three.js / Skia (mesmo mesh do PC)
│   ├── Waveform.tsx       // Audio visualizer real-time
│   └── Transcript.tsx     // Live captions
├── native/
│   ├── AudioModule.ts     // React Native Audio (TTS/STT local)
│   ├── PushModule.ts      // Expo push / FCM / APNs
│   ├── ShortcutsModule.ts // iOS Shortcuts / Android App Shortcuts
│   └── WidgetModule.tsx   // Lock screen / home screen widgets
```

**Features killer:**
- Widget "Jarvis: O que tem hoje?" na lock screen
- "Ei Siri, pergunta pro Jarvis..." → abre app + passa comando
- Notificação rica: "CPU 94% — [Ver] [Otimizar] [Ignorar]"
- Audio streaming bidirecional (walkie-talkie mode)
- Offline-first: cache último estado, sync quando online

---

## 🎯 NÍVEL 7: "Jarvis programa comigo" — IDE Integration Real

**O que falta:** `code_helper`/`dev_agent` são bons, mas não vivem *dentro* do editor.

### VS Code Extension (`jarvis-vscode`)
```typescript
// package.json contributes
{
  "commands": [
    { "command": "jarvis.chat", "title": "Jarvis: Chat", "icon": "$(sparkle)" },
    { "command": "jarvis.explain", "title": "Jarvis: Explain Selection" },
    { "command": "jarvis.refactor", "title": "Jarvis: Refactor This" },
    { "command": "jarvis.test", "title": "Jarvis: Generate Tests" },
    { "command": "jarvis.debug", "title": "Jarvis: Debug This Error" },
    { "command": "jarvis.commit", "title": "Jarvis: Write Commit Message" }
  ],
  "keybindings": [
    { "command": "jarvis.chat", "key": "ctrl+shift+j" },
    { "command": "jarvis.explain", "key": "ctrl+shift+e" }
  ],
  "views": {
    "jarvis": [
      { "id": "jarvis.chat", "name": "Jarvis Chat" },
      { "id": "jarvis.context", "name": "Context Files" },
      { "id": "jarvis.tasks", "name": "Agent Tasks" }
    ]
  }
}

// Backend: WebSocket para main.py (mesmo protocolo do dashboard)
// Context: arquivos abertos, git diff, diagnostics, terminal output
```

**Killer feature:** "Jarvis, roda os testes e me avisa se quebrar" → monitora test runner em background, notifica no HUD + VS Code + mobile.

---

## 🎯 NÍVEL 8: "Jarvis fala *minha* língua" — Wake Word Personalizado + Voice Cloning

**O que falta:** "Hey Jarvis" fixo. Tu quer "Hey Ramma", "Oi Chefe", "Computador".

### Opção A: openWakeWord custom model
```bash
# Treina teu próprio modelo (precisa ~50-100 amostras)
pip install openwakeword
python -m openwakeword.train \
  --wake_word "hey_ramma" \
  --samples ./my_samples/ \
  --epochs 50
# Gera: hey_ramma.onnx → coloca em core/wake_word_models/
```

### Opção B: Porcupine (Picovoice) — mais preciso, grátis p/ uso pessoal
```python
# core/wake_word_porcupine.py
import pvporcupine

class PorcupineWakeWord:
    def __init__(self, access_key, keyword_paths=None):
        self.handle = pvporcupine.create(
            access_key=access_key,
            keyword_paths=keyword_paths or [pvporcupine.KEYWORD_PATHS["jarvis"]],
            sensitivities=[0.7]
        )
    
    def process(self, pcm):  # pcm = 16kHz, 16-bit, mono
        return self.handle.process(pcm) >= 0
```

### Voice Cloning (TTS com tua voz)
- **ElevenLabs** (clonado, 30min áudio) — melhor qualidade
- **Coqui XTTS v2** (local, 6s áudio) — offline, 16 línguas
- **Fish Speech** (local, few-shot) — promissor

---

## 🎯 NÍVEL 9: "Jarvis não esquece" — Conversation History Real + Busca

**O que falta:** Sessão atual tem memória, mas histórico de *todas* conversas não é pesquisável.

### `plugins/conversation_history.py`
```python
PLUGIN = {
    "name": "conversation_history",
    "description": "Busca, replay e análise de todo histórico de conversas",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "enum": [
                "search", "replay", "summarize_period", "export", "stats"
            ]},
            "query": {"type": "STRING"},
            "date_from": {"type": "STRING"},
            "date_to": {"type": "STRING"},
            "top_k": {"type": "INTEGER", "default": 10}
        },
        "required": ["action"]
    }
}

# Storage: SQLite FTS5 + vetores (sqlite-vec) ou LanceDB
# Schema:
# conversations(id, session_id, start_time, end_time, summary, tokens)
# turns(id, conversation_id, role, content, audio_path, tools_used, metadata)
```

**Features:**
- "Jarvis, o que a gente falou sobre React mês passado?"
- "Reproduz a conversa de ontem 14h" (áudio + transcript)
- "Resume minhas últimas 50 conversas" → padrões, tópicos, evolução
- Export Markdown/JSON para Obsidian/Notion

---

## 🎯 NÍVEL 10: "Jarvis é seguro" — Sandbox + Permissões Granulares + Auditoria

**O que falta:** Hoje: confiança total. Jarvis empresarial/pessoal avançado precisa *controle*.

### `core/security.py`
```python
class PermissionGate:
    """
    Cada tool declara risco. Usuário aprova uma vez ou sempre.
    """
    RISK_LEVELS = {
        "read_only": 0,      # file_read, web_search, weather
        "write_local": 1,    # file_write, create_folder
        "system_control": 2, # volume, brightness, wifi
        "app_control": 3,    # open_app, close_app, keystrokes
        "network_action": 4, # send_message, api_call, browser_navigate
        "destructive": 5,    # delete, shutdown, restart, format
        "financial": 6,      # payments, crypto, banking
        "admin": 7           # install_software, drivers, registry
    }
    
    def check(self, tool_name, params, context) -> PermissionResult:
        risk = self.get_risk(tool_name)
        policy = self.get_policy(tool_name)  # allow/ask/deny
        
        if policy == "allow": return PermissionResult.ALLOWED
        if policy == "deny": return PermissionResult.DENIED
        
        # ASK: mostra no HUD + mobile + desktop notification
        return self.request_approval(tool_name, params, risk, context)

class AuditLog:
    """Log imutável (append-only) de TUDO que o Jarvis fez."""
    def log(self, event: AuditEvent):
        # Hash chain: cada entry hash(prev + current) → tamper-evident
        # Assinatura Ed25519 opcional
        pass
```

---

## 📋 ROADMAP SUGERIDO (Próximos 3 Meses)

| Semana | Foco | Entregável |
|--------|------|------------|
| 1-2 | **Barge-in** | Interrupção por voz funcional |
| 3-4 | **Local RAG** | Indexa ~/Documents + ~/Code, busca com citações |
| 5-6 | **Agent Mode** | "Jarvis, organiza minha vida" → plano + executa |
| 7-8 | **Home Assistant** | Câmeras, sensores, automações no HUD |
| 9-10 | **Behavioral Engine** | Aprende rotinas, sugere proativamente |
| 11-12 | **Mobile App (MVP)** | React Native: chat, status, push, widget |
| 13-14 | **VS Code Extension** | Chat inline, explain, debug, commit |
| 15-16 | **Wake Word Custom** | Treina "Hey Ramma" + Voice Cloning (XTTS) |
| 17-18 | **Conversation History** | SQLite FTS5 + busca semântica full-history |
| 19-20 | **Security Gate** | Permissões granulares + audit log imutável |

---

## 🛠️ COMEÇAR AGORA — 3 Passos Imediatos

```bash
# 1. Barge-in (maior impacto UX)
pip install webrtcvad
# Cria core/barge_in.py + integra no main.py loop de TTS

# 2. Local RAG (maior utilidade)
pip install sentence-transformers faiss-cpu watchdog
# Cria plugins/local_rag.py + indexer background

# 3. Conversation History (base p/ tudo)
pip install sqlite-vec  # ou pip install lancedb
# Cria plugins/conversation_history.py
```

---

## 💡 DICA DE OURO

> **Não tente tudo junto.** O Mark LVI já é *muito* mais que 99% dos "Jarvis" por aí.
> 
> Escolhe **UMA** feature que mais te incomoda *hoje* e implementa ela bem.
> 
> Minha sugestão: **Barge-in** (Nível 1). Muda a sensação de "ferramenta" pra "parceiro de conversa" instantaneamente.

---

*Arquivo salvo em: `D:\Projetos\Ramma\JARVIS_NEXT_LEVEL.md`*
*Base: Mark LVI (commit 821976a) — 2026-12-14*