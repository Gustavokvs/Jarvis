# Novas Funcionalidades Implementadas - Ramma

## 1. Integração com Spotify 🎵

### Arquivo: `actions/spotify_control.py`

**Três novas actions descobertas automaticamente:**

| Action | Descrição | Parâmetros |
|--------|-----------|------------|
| `spotify_control` | Controla reprodução: play, pause, next, previous, volume, info, add_to_playlist | `acao` (obrigatório), `volume` (0-100), `playlist_id` |
| `spotify_search_play` | Busca e toca música/artista/álbum no Spotify | `query` (obrigatório), `tipo` (track/artist/album/playlist) |
| `spotify_playlist` | Gerencia playlists: listar, criar | `acao` (listar/criar), `nome` (para criar) |

### Implementação Técnica

**Duas camadas de controle (fallback automático):**

1. **Windows Media Control API (SMTC)** — Prioritária
   - Usa `winsdk.windows.media.control` (Windows 10+)
   - Funciona para QUALQUER app de mídia registrado no Windows (Spotify, YouTube Music, VLC, navegadores)
   - Controle nativo: play, pause, next, previous, info (título, artista, álbum, status)

2. **Spotify Local HTTP API** — Fallback
   - Spotify Desktop expõe API local em `localhost:4370` ou `localhost:4380`
   - Sem autenticação necessária para controle básico
   - Fallback final: teclas de mídia via `pyautogui` (playpause, nexttrack, prevtrack)

### Exemplos de Uso por Voz

```
"Spotify play"                    → spotify_control(acao="play")
"Pause o Spotify"                 → spotify_control(acao="pause")
"Próxima música"                  → spotify_control(acao="next")
"Volta a música"                  → spotify_control(acao="previous")
"Volume do Spotify 50"            → spotify_control(acao="volume", volume=50)
"O que tá tocando no Spotify?"    → spotify_control(acao="info")
"Adiciona essa música na minha playlist" → spotify_control(acao="add_to_playlist", playlist_id="...")
"Toca Bohemian Rhapsody"          → spotify_search_play(query="Bohemian Rhapsody")
"Busca playlists de rock"         → spotify_search_play(query="rock", tipo="playlist")
"Lista minhas playlists"          → spotify_playlist(acao="listar")
"Cria playlist 'Treino'"          → spotify_playlist(acao="criar", nome="Treino")
```

---

## 2. Interrupção por Voz 🗣️

### Arquivos Novos/Modificados

| Arquivo | Mudança |
|---------|---------|
| `core/voice_interrupt.py` | **NOVO** - Sistema completo de VAD + gerenciador de interrupção |
| `core/tts.py` | TTSPlayer integra automaticamente com interrupção por voz |
| `core/action_loader.py` | Suporte a múltiplas tools por arquivo (`TOOLS` list) |
| `main.py` | Inicialização do gerenciador, wrapper TTS, handlers de interrupção |

### Como Funciona

**Arquitetura:**
```
┌─────────────────────────────────────────────────────────────┐
│                    InterruptionManager                      │
├─────────────────────────────────────────────────────────────┤
│  • Inicia VAD quando TTS começa a falar                    │
│  • Para VAD quando TTS termina ou é interrompido           │
│  • Chama handlers registrados ao detectar fala do usuário  │
└─────────────────────────────────────────────────────────────┘
                            │
              ┌─────────────┴─────────────┐
              ▼                           ▼
    ┌─────────────────┐          ┌─────────────────┐
    │   TTS Local     │          │   Gemini Live   │
    │ (PipelineEngine)│          │   (main.py)     │
    └────────┬────────┘          └────────┬────────┘
             │                            │
             ▼                            ▼
    wrap_tts_with_interrupt()      self.interrupt()
    (on_tts_start/stop)            (para áudio + cancela geração)
```

**VAD (Voice Activity Detection):**
- Biblioteca: `webrtcvad` (leve, offline, sem download de modelo)
- Aggressividade configurável (0-3, padrão 2)
- Detecção baseada em frames consecutivos de fala (padrão: 3 frames)
- Duração mínima de fala antes de interromper (padrão: 300ms)
- Gain de microfone configurável (padrão: 1.5x)
- Threshold RMS mínimo para evitar falsos positivos

**Integração Automática:**
1. TTSPlayer detecta `enable_voice_interrupt=True` no config
2. Ao iniciar `speak()`, chama `interrupt_manager.on_tts_start()`
3. Ao terminar (normal ou erro), chama `interrupt_manager.on_tts_stop()`
4. PipelineEngine: TTS provider é wrapped com `wrap_tts_with_interrupt()`
5. Handler registrado em `main.py` chama `self.interrupt()` (para áudio + cancela geração LLM)

### Configuração (em `main.py`)

```python
from core.voice_interrupt import InterruptConfig

self._interrupt_manager = init_voice_interrupt(InterruptConfig(
    mode="phrase",                    # phrase-based mode (recommended)
    interrupt_phrases=(               # phrases that trigger interruption
        "ramma para de falar", "ramma para", "ramma, para",
        "para de falar", "para ramma", "calma ramma", "espera ramma",
        "rampa para de falar",       # common misrecognition
        # ASR error variations for "Ramma"
        "gama para de falar", "gama para", "hama para de falar", "hama para",
        "hamma para de falar", "hamma para", "rama para de falar", "rama para",
        "amma para de falar", "amma para", "rahma para de falar", "rahma para",
        "lamma para de falar", "lamma para",
    ),
    record_duration_s=2.5,           # seconds to record after speech detected
    min_speech_duration_ms=150,      # min speech before recording (faster response)
    vad_aggressiveness=2,            # VAD sensitivity (0-3, 2=balanced)
    mic_gain=1.0,                    # NO additional gain (main callback applies MIC_GAIN=6.0)
    min_rms_threshold=0.01,          # min energy threshold (for 6x boosted audio)
))
```

### Comportamento

| Cenário | O que acontece |
|---------|----------------|
| Usuário fala enquanto assistente fala | VAD detecta → `interrupt()` chamado → TTS para + geração LLM cancelada |
| Assistente termina de falar | VAD para automaticamente (zero custo) |
| Push-to-talk ativo | VAD não inicia (o botão controla) |
| Wake word ativo | VAD funciona normalmente |
| Troca de microfone | `_on_audio_device_change` atualiza device do VAD |

### Dependência Opcional

```bash
pip install webrtcvad
```
- Requer Microsoft Visual C++ Build Tools no Windows para compilar
- Se não instalado: sistema loga aviso e desabilita interrupção por voz graciosamente
- Funciona sem webrtcvad (apenas sem interrupção por voz)

---

## 3. Suporte a Múltiplas Tools por Arquivo

### Mudança em `core/action_loader.py`

Agora actions podem exportar:
- `TOOL` (dict único) — comportamento original
- `TOOLS` (list de dicts) — **NOVO**, múltiplas tools em um arquivo

```python
# actions/minha_action.py
TOOLS = [
    {"name": "ferramenta_1", "description": "...", "parameters": {...}, "handler": func1},
    {"name": "ferramenta_2", "description": "...", "parameters": {...}, "handler": func2},
]
```

Usado pelo `spotify_control.py` para agrupar 3 tools relacionadas em um arquivo.

---

## Validação

```bash
# Syntax check
python -m py_compile main.py actions/spotify_control.py core/voice_interrupt.py core/tts.py core/action_loader.py

# Imports
python -c "from actions.spotify_control import TOOLS; print([t['name'] for t in TOOLS])"
python -c "from core.voice_interrupt import InterruptionManager; print('OK')"
python -c "from core.tts import create_tts_player; print('OK')"
python -c "import main; print('OK')"

# Action discovery
python -c "from core.action_loader import discover_actions; from pathlib import Path; r=discover_actions(Path('actions')); print([n for n in r.names() if 'spotify' in n])"
# Output: ['spotify_control', 'spotify_search_play', 'spotify_playlist']
```

---

## Próximos Passos Recomendados

1. **Instalar webrtcvad** para ativar interrupção por voz:
   ```bash
   # Instalar Visual C++ Build Tools primeiro (Windows)
   pip install webrtcvad
   ```

2. **Testar Spotify** com app aberto:
   - "Spotify play"
   - "O que tá tocando?"
   - "Próxima música"

3. **Testar interrupção por voz**:
   - Inicie uma resposta longa
   - Fale "Para" ou "Escuta" enquanto fala
   - Assistente deve parar imediatamente

4. **Ajustar sensibilidade** se necessário:
   - `vad_aggressiveness=3` para mais sensível
   - `min_speech_duration_ms=500` para evitar falsos positivos
   - `mic_gain=2.0` se microfone for baixo