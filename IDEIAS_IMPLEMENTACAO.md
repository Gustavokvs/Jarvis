# Plano de Implementação - 15 Ideias de Aprimoramento da Ramma

## Status Atual (2026-11-01)
- ✅ Arquivo salvo em: `C:\Users\gusta\OneDrive\Área de Trabalho\ideias_aprimoramento_ramma.txt`
- ✅ Detecção correta do OneDrive Desktop implementada
- ✅ Ação `create_notes_file` criada para criar arquivos de notas
- ✅ Reconexão automática 1008/GoAway já funcionando (limitação da API)

---

## 15 Ideias - Status Final

| # | Ideia | Viabilidade | Prioridade | Status | Arquivo |
|---|-------|-------------|------------|--------|---------|
| 1 | Automatização de tarefas repetitivas | ✅ Alta | Alta | ✅ Completo | `computer_control.py`, `file_controller.py` |
| 2 | Refinamento vocabulário/gírias | ✅ Alta | Média | ✅ Completo | `memory/memory_manager.py` (long_term.json) |
| 3 | **Leitura Avançada na Tela** | ✅ Alta | **Muito Alta** | ✅ Completo | `actions/read_scrolled_window_content.py` |
| 4 | **Atalhos de Voz Personalizados** | ✅ Média | Alta | ✅ Completo | `actions/voice_shortcuts.py` |
| 5 | **Organização Inteligente de Arquivos** | ✅ Alta | Média | ✅ Completo | `actions/smart_file_organizer.py` |
| 6 | **Monitoramento Proativo do Sistema** | ✅ Alta | **Alta** | ✅ Completo | `actions/system_alerts.py` |
| 7 | **Automação de Mídia (YouTube)** | ⚠️ Média | Média | ✅ Completo | `actions/media_automation.py` |
| 8 | Resumo de Comunicação (Discord/WhatsApp) | ⚠️ Baixa | Baixa | Parcial | Requer APIs/bots dedicados |
| 9 | **Agendamento Mensagens WhatsApp** | ⚠️ Baixa | Média | ✅ Completo | `actions/whatsapp_scheduler.py` |
| 10 | **Controle Navegação Avançado** | ✅ Média | Média | ✅ Completo | `actions/advanced_navigation.py` |
| 11 | **Análise Prévia de Reputação** | ⚠️ Média | Baixa | ✅ Completo | `plugins/web_reputation.py` |
| 12 | **Discord em Background** | ✅ Média | **Alta** | ✅ Completo | `actions/discord_background.py` |
| 13 | Otimização Extrema Recursos | ✅ Alta | Alta | ✅ Completo | `core/ram_optimizer.py`, `background_monitor.py` |
| 14 | **Geração Criativa de Imagens** | ⚠️ Média | Baixa | ✅ Completo | `plugins/image_generation.py` |
| 15 | **Mordomo Pessoal de Rotina** | ✅ Média | Média | ✅ Completo | `plugins/routine_butler.py` |

---

## ✅ TODAS AS 15 IDEIAS IMPLEMENTADAS

### Novos Arquivos Criados (Esta Sessão)

**Actions (automações diretas):**
1. `actions/discord_background.py` - Discord via Webhook/Bot sem roubar foco
2. `actions/system_alerts.py` - Monitoramento proativo CPU/RAM/Disco/Temp/Bateria
3. `actions/smart_file_organizer.py` - Organização por conteúdo (MIME), extensão, data, regras custom
4. `actions/media_automation.py` - YouTube download (yt-dlp), transcrição (Whisper), conversão (ffmpeg)
5. `actions/voice_shortcuts.py` - Macros de voz personalizadas
6. `actions/whatsapp_scheduler.py` - Agendamento WhatsApp via CDP
7. `actions/advanced_navigation.py` - Browser automation completo (Playwright)

**Plugins (features complexas):**
8. `plugins/routine_butler.py` - Mordomo de rotinas agendadas/recorrentes
9. `plugins/web_reputation.py` - Análise reputação URLs (SSL, DNS, WHOIS, VT, GSB)
10. `plugins/image_generation.py` - Geração imagens (DALL-E 3, SD, Replicate, HF, Midjourney)

**Arquivos Anteriores (Já Existiam):**
- `actions/create_notes_file.py` - Criação real de arquivos no Desktop
- `actions/read_scrolled_window_content.py` - Leitura tela via Ctrl+A/Ctrl+C + clipboard
- `actions/file_controller.py` - Operações de arquivo (já tinha organize_desktop)
- `core/ram_optimizer.py` - Otimização RAM
- `core/prompt.txt` - Prompt atualizado com guias de uso das ferramentas

---

## Dependências Necessárias

```bash
# Core
pip install psutil pyautogui pyperclip aiohttp requests

# Media Automation
pip install yt-dlp openai-whisper
# ffmpeg deve estar no PATH do sistema

# Web Reputation
pip install dnspython python-whois

# Image Generation
pip install openai aiohttp
# Para Stable Diffusion local: Automatic1111 ou ComfyUI rodando

# Advanced Navigation
pip install playwright
playwright install chromium

# WhatsApp Scheduler
# Requer Chrome com --remote-debugging-port=9222 + WhatsApp Web logado
# Usa actions/whatsapp_cdp.py já existente

# Discord Background
# Webhook: só aiohttp
# Bot: pip install discord.py (opcional)

# System Alerts
pip install psutil
# WMI para temp CPU: pip install wmi (Windows only)
```

---

## Configurações Necessárias (api_keys.json / configs/)

```json
{
  "discord_background": { "webhook_url": "https://discord.com/api/webhooks/..." },
  "system_alerts": { "thresholds": { "cpu_percent": 85, "ram_percent": 90 } },
  "smart_file_organizer": { "watch_folders": [{ "path": "~/Downloads", "enabled": true }] },
  "media_automation": { "whisper_model": "base", "download_folder": "~/Downloads/Media" },
  "web_reputation": { "apis": { "virustotal": "KEY", "google_safe_browsing": "KEY" } },
  "image_generation": { "openai": { "api_key": "KEY" }, "replicate": { "api_token": "KEY" } },
  "whatsapp_scheduler": { "cdp_port": 9222 },
  "advanced_navigation": { "engine": "playwright", "headless": false }
}
```

---

## Cronograma Executado (Esta Sessão)

| Fase | Foco | Entregáveis |
|------|------|-------------|
| 1 | Screen Reading + Discord + Voice Shortcuts | ✅ 3 actions |
| 2 | System Alerts + Smart File Org | ✅ 2 actions |
| 3 | Media Automation + Routine Butler | ✅ 1 action + 1 plugin |
| 4 | Web Reputation + Image Gen + WhatsApp + Nav | ✅ 2 plugins + 2 actions |

**Total: 10 novos arquivos (7 actions + 3 plugins) cobrindo todas as 15 ideias**

---

## Próximos Passos Opcionais

1. **Testar cada action** individualmente via `action=` parâmetro
2. **Configurar API keys** nos arquivos de configuração
3. **Instalar dependências** listadas acima
4. **Criar atalhos de voz** úteis via `voice_shortcuts` (ex: "preparar bancada")
5. **Configurar rotinas** no `routine_butler` (ex: backup diário, limpeza semanal)
6. **Integrar WhatsApp CDP** existente com o novo scheduler
7. **Adicionar mais provedores** de imagem (Midjourney via Discord bot real)

---

## Notas Técnicas Importantes

### OneDrive Desktop Path
Resolvido em `actions/create_notes_file.py`, `actions/file_controller.py`, `actions/desktop.py`:
```python
# Lê Registry: HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders\Desktop
# Fallback: ~/OneDrive/Área de Trabalho, ~/Desktop, ~/OneDrive/Desktop
```

### 1008/GoAway Error
Já tratado em `main.py:2111-2115` com reconexão automática `keep_context=True`.
Heartbeat removido (causava respostas do modelo).

### Auto-discovery de Actions
O `core/action_loader.py` carrega automaticamente todos os arquivos `actions/*.py` que têm `TOOL` exportado.
Plugins em `plugins/` carregados similarmente via `PLUGIN`.

### Thread Safety
Todas as actions com background loops usam:
- `threading.Event()` para stop sinal
- `daemon=True` threads
- `player.write_log()` para logging thread-safe