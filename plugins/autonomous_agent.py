# pyright: reportCallIssue=false, reportArgumentType=false, reportOptionalMemberAccess=false
# pyright: reportAttributeAccessIssue=false, reportOptionalSubscript=false, reportOptionalCall=false
"""
Autonomous Agent Mode — Executa objetivos complexos multi-etapa com planejamento e checkpoints.

100% local: usa LLM local (Ollama/LM Studio) + ferramentas já existentes.
Configuração via config/api_keys.json ou variáveis de ambiente.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

# Lazy imports for heavy modules
from core.lazyimport import LazyModule, installed

_REQUESTS = installed("requests")
requests = LazyModule("requests") if _REQUESTS else None


@dataclass
class Step:
    """Um passo atômico no plano."""
    id: str
    description: str
    tool: str
    parameters: dict
    depends_on: list[str] = field(default_factory=list)
    status: str = "pending"  # pending, running, completed, failed
    result: Any = None
    error: str = ""


@dataclass
class Checkpoint:
    """Checkpoint de progresso do agente."""
    step_id: str
    step_description: str
    result: Any
    timestamp: float
    memory_snapshot: dict = field(default_factory=dict)


@dataclass
class Plan:
    """Plano completo do agente."""
    objective: str
    steps: list[Step]
    created_at: float
    checkpoints: list[Checkpoint] = field(default_factory=list)
    status: str = "planned"  # planned, running, paused, completed, failed


class LLMClient:
    """Cliente LLM unificado para vários backends (Ollama, LM Studio, OpenAI-compatível)."""

    def __init__(self, config: dict):
        self.config = config
        self.backend = config.get("backend", "ollama")  # ollama, lmstudio, openai, custom
        self.base_url = config.get("base_url", "http://localhost:11434")
        self.model = config.get("model", "llama3")
        self.api_key = config.get("api_key", "")
        self.timeout = config.get("timeout", 120)

    async def generate(self, prompt: str) -> str:
        """Gera resposta do LLM."""
        if self.backend == "ollama":
            return await self._ollama_generate(prompt)
        elif self.backend == "lmstudio":
            return await self._lmstudio_generate(prompt)
        elif self.backend == "openai":
            return await self._openai_generate(prompt)
        elif self.backend == "custom":
            return await self._custom_generate(prompt)
        else:
            raise ValueError(f"Backend desconhecido: {self.backend}")

    async def _ollama_generate(self, prompt: str) -> str:
        if not _REQUESTS:
            raise RuntimeError("requests não instalado. pip install requests")
        try:
            resp = requests.post(
                f"{self.base_url}/api/generate",
                json={"model": self.model, "prompt": prompt, "stream": False, "options": {"temperature": 0.3}},
                timeout=self.timeout
            )
            resp.raise_for_status()
            return resp.json().get("response", "")
        except Exception as e:
            raise RuntimeError(f"Ollama error: {e}")

    async def _lmstudio_generate(self, prompt: str) -> str:
        if not _REQUESTS:
            raise RuntimeError("requests não instalado. pip install requests")
        try:
            # LM Studio usa API compatível OpenAI
            headers = {"Content-Type": "application/json"}
            if self.api_key:
                headers["Authorization"] = f"Bearer {self.api_key}"
            resp = requests.post(
                f"{self.base_url}/v1/chat/completions",
                headers=headers,
                json={
                    "model": self.model,
                    "messages": [{"role": "user", "content": prompt}],
                    "temperature": 0.3,
                    "stream": False
                },
                timeout=self.timeout
            )
            resp.raise_for_status()
            data = resp.json()
            return data["choices"][0]["message"]["content"]
        except Exception as e:
            raise RuntimeError(f"LM Studio error: {e}")

    async def _openai_generate(self, prompt: str) -> str:
        if not _REQUESTS:
            raise RuntimeError("requests não instalado. pip install requests")
        try:
            headers = {"Content-Type": "application/json", "Authorization": f"Bearer {self.api_key}"}
            resp = requests.post(
                f"{self.base_url}/v1/chat/completions",
                headers=headers,
                json={
                    "model": self.model,
                    "messages": [{"role": "user", "content": prompt}],
                    "temperature": 0.3,
                    "stream": False
                },
                timeout=self.timeout
            )
            resp.raise_for_status()
            data = resp.json()
            return data["choices"][0]["message"]["content"]
        except Exception as e:
            raise RuntimeError(f"OpenAI-compatible error: {e}")

    async def _custom_generate(self, prompt: str) -> str:
        # Backend customizado - usuário define endpoint e formato
        if not _REQUESTS:
            raise RuntimeError("requests não instalado. pip install requests")
        try:
            custom_config = self.config.get("custom", {})
            endpoint = custom_config.get("endpoint", f"{self.base_url}/generate")
            method = custom_config.get("method", "POST")
            headers = custom_config.get("headers", {"Content-Type": "application/json"})
            json_template = custom_config.get("json_template", {"prompt": "{prompt}", "model": "{model}"})

            # Substitui placeholders
            import copy
            payload = copy.deepcopy(json_template)
            payload_str = json.dumps(payload).replace("{prompt}", prompt).replace("{model}", self.model)
            payload = json.loads(payload_str)

            resp = requests.request(method, endpoint, headers=headers, json=payload, timeout=self.timeout)
            resp.raise_for_status()
            data = resp.json()

            # Extrai resposta via path configurado
            response_path = custom_config.get("response_path", "response")
            for key in response_path.split("."):
                data = data.get(key, "")
            return str(data)
        except Exception as e:
            raise RuntimeError(f"Custom backend error: {e}")


class AutonomousAgent:
    """
    Agente autônomo que planeja e executa objetivos complexos.

    Fluxo:
    1. Recebe objetivo → LLM quebra em passos atômicos
    2. Executa passos sequencialmente com checkpoints
    3. A cada N passos, pede confirmação (se habilitado)
    4. Retorna resumo final
    """

    def __init__(
        self,
        llm_client: LLMClient,
        tool_registry: dict,
        memory,
        config: Optional[dict] = None
    ):
        self.llm = llm_client
        self.tools = tool_registry
        self.memory = memory
        self.config = config or {}
        self.max_steps = self.config.get("max_steps", 20)
        self.require_confirmation = self.config.get("require_confirmation", True)
        self.checkpoint_interval = self.config.get("checkpoint_interval", 3)
        self.confirmation_callback: Optional[Callable] = None

        # Estado
        self.current_plan: Optional[Plan] = None
        self._running = False
        self._paused = False
        self._cancel_event = threading.Event()

    def set_confirmation_callback(self, callback: Callable[[str], bool]):
        """Define callback para pedir confirmação ao usuário."""
        self.confirmation_callback = callback

    async def plan(self, objective: str) -> Plan:
        """Gera plano via LLM."""
        available_tools = self._get_available_tools()

        prompt = self._build_planning_prompt(objective, available_tools)

        # Chama LLM para planejar
        response = await self.llm.generate(prompt)

        # Parse do plano
        plan = self._parse_plan(objective, response)
        return plan

    def _get_available_tools(self) -> list[dict]:
        """Retorna lista de ferramentas disponíveis."""
        tools = []
        for name, tool in self.tools.items():
            if hasattr(tool, 'parameters'):
                tools.append({
                    "name": name,
                    "description": tool.get("description", ""),
                    "parameters": tool.get("parameters", {})
                })
            elif callable(tool):
                tools.append({
                    "name": name,
                    "description": getattr(tool, '__doc__', ''),
                    "parameters": {}
                })
        return tools

    def _build_planning_prompt(self, objective: str, tools: list[dict]) -> str:
        """Constrói prompt para o LLM planejar."""
        tools_desc = "\n".join([
            f"- {t['name']}: {t['description']}"
            for t in tools
        ])

        return f"""Você é um agente autônomo que quebra objetivos complexos em passos atômicos executáveis.

OBJETIVO: {objective}

FERRAMENTAS DISPONÍVEIS:
{tools_desc}

REGRAS:
1. Cada passo deve usar UMA ferramenta apenas
2. Passos devem ser atômicos e independentes quando possível
3. Use 'depends_on' para passos que precisam de resultados anteriores
4. Máximo {self.max_steps} passos
5. Retorne APENAS JSON válido

FORMATO DE RESPOSTA:
{{
  "steps": [
    {{
      "id": "step_1",
      "description": "Descrição clara do que fazer",
      "tool": "nome_da_ferramenta",
      "parameters": {{"param": "valor"}},
      "depends_on": []
    }}
  ]
}}"""

    def _parse_plan(self, objective: str, response: str) -> Plan:
        """Parseia resposta do LLM em objeto Plan."""
        try:
            # Extrai JSON da resposta
            start = response.find('{')
            end = response.rfind('}') + 1
            if start >= 0 and end > start:
                data = json.loads(response[start:end])
            else:
                data = json.loads(response)
        except Exception:
            # Fallback: plano simples
            data = {"steps": []}

        steps = []
        for i, s in enumerate(data.get("steps", [])[:self.max_steps]):
            steps.append(Step(
                id=s.get("id", f"step_{i+1}"),
                description=s.get("description", ""),
                tool=s.get("tool", ""),
                parameters=s.get("parameters", {}),
                depends_on=s.get("depends_on", [])
            ))

        return Plan(
            objective=objective,
            steps=steps,
            created_at=time.time()
        )

    async def run(self, objective: str) -> dict:
        """Executa objetivo completo com planejamento e checkpoints."""
        self._cancel_event.clear()
        self._running = True
        self._paused = False

        try:
            # 1. PLANEJAMENTO
            print(f"[AutonomousAgent] Planejando: {objective}")
            plan = await self.plan(objective)
            self.current_plan = plan

            if not plan.steps:
                return {"status": "failed", "error": "Nenhum passo gerado"}

            plan.status = "running"

            # 2. EXECUÇÃO
            completed = 0
            for i, step in enumerate(plan.steps):
                if self._cancel_event.is_set():
                    plan.status = "cancelled"
                    break

                while self._paused:
                    await asyncio.sleep(0.5)
                    if self._cancel_event.is_set():
                        break

                if self._cancel_event.is_set():
                    break

                print(f"[AutonomousAgent] Executando passo {i+1}/{len(plan.steps)}: {step.description}")

                # Verifica dependências
                if not self._check_dependencies(step, plan):
                    step.status = "failed"
                    step.error = "Dependências não atendidas"
                    plan.status = "failed"
                    break

                # Executa passo
                step.status = "running"
                try:
                    result = await self._execute_step(step)
                    step.result = result
                    step.status = "completed"
                    completed += 1

                    # Checkpoint
                    if (i + 1) % self.checkpoint_interval == 0:
                        checkpoint = Checkpoint(
                            step_id=step.id,
                            step_description=step.description,
                            result=result,
                            timestamp=time.time(),
                            memory_snapshot=self._snapshot_memory()
                        )
                        plan.checkpoints.append(checkpoint)

                        # Pede confirmação se habilitado
                        if self.require_confirmation and self.confirmation_callback:
                            should_continue = await self._ask_continue(plan, i + 1)
                            if not should_continue:
                                plan.status = "paused"
                                self._paused = True
                                return {"status": "paused", "plan": self._plan_to_dict(plan)}

                except Exception as e:
                    step.status = "failed"
                    step.error = str(e)
                    plan.status = "failed"
                    print(f"[AutonomousAgent] Erro no passo: {e}")
                    break

            if plan.status == "running":
                plan.status = "completed"

            return {"status": plan.status, "plan": self._plan_to_dict(plan)}

        finally:
            self._running = False

    def _check_dependencies(self, step: Step, plan: Plan) -> bool:
        """Verifica se dependências do passo estão completas."""
        for dep_id in step.depends_on:
            dep_step = next((s for s in plan.steps if s.id == dep_id), None)
            if not dep_step or dep_step.status != "completed":
                return False
        return True

    async def _execute_step(self, step: Step) -> Any:
        """Executa um único passo."""
        tool = self.tools.get(step.tool)
        if not tool:
            raise ValueError(f"Ferramenta não encontrada: {step.tool}")

        # Prepara parâmetros substituindo referências a resultados anteriores
        params = self._resolve_parameters(step.parameters, self.current_plan)

        # Executa ferramenta
        if hasattr(tool, 'handler'):
            # Plugin com handler
            return await tool.handler(params)
        elif callable(tool):
            # Função direta
            if asyncio.iscoroutinefunction(tool):
                return await tool(**params)
            else:
                return tool(**params)
        elif hasattr(tool, '__call__'):
            return await tool(**params)
        else:
            raise ValueError(f"Ferramenta não executável: {step.tool}")

    def _resolve_parameters(self, params: dict, plan: Plan) -> dict:
        """Resolve referências a resultados de passos anteriores."""
        resolved = {}
        for key, value in params.items():
            if isinstance(value, str) and value.startswith("{{step_"):
                # Referência: {{step_id.result_field}}
                ref = value[2:-2]  # remove {{ }}
                if ".result" in ref:
                    step_id, field = ref.split(".result")
                    if field.startswith("."):
                        field = field[1:]
                    step_obj = next((s for s in plan.steps if s.id == step_id), None)
                    if step_obj and step_obj.result:
                        if field:
                            resolved[key] = step_obj.result.get(field) if isinstance(step_obj.result, dict) else getattr(step_obj.result, field, None)
                        else:
                            resolved[key] = step_obj.result
                    else:
                        resolved[key] = value  # mantém original se não achar
                else:
                    resolved[key] = value
            else:
                resolved[key] = value
        return resolved

    def _snapshot_memory(self) -> dict:
        """Cria snapshot da memória para checkpoint."""
        if hasattr(self.memory, 'get_snapshot'):
            return self.memory.get_snapshot()
        return {}

    async def _ask_continue(self, plan: Plan, completed_steps: int) -> bool:
        """Pede confirmação para continuar."""
        if not self.confirmation_callback:
            return True

        remaining = len(plan.steps) - completed_steps
        msg = (
            f"✅ {completed_steps} passos concluídos. "
            f"Restam {remaining}. Continuar?"
        )

        # Executa callback em thread separada para não bloquear
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, self.confirmation_callback, msg)

    def _plan_to_dict(self, plan: Plan) -> dict:
        """Converte Plan para dict serializável."""
        return {
            "objective": plan.objective,
            "status": plan.status,
            "steps": [
                {
                    "id": s.id,
                    "description": s.description,
                    "tool": s.tool,
                    "parameters": s.parameters,
                    "depends_on": s.depends_on,
                    "status": s.status,
                    "result": s.result,
                    "error": s.error
                }
                for s in plan.steps
            ],
            "checkpoints": [
                {
                    "step_id": c.step_id,
                    "step_description": c.step_description,
                    "result": c.result,
                    "timestamp": c.timestamp
                }
                for c in plan.checkpoints
            ],
            "created_at": plan.created_at
        }

    def pause(self):
        """Pausa execução."""
        self._paused = True

    def resume(self):
        """Retoma execução."""
        self._paused = False

    def cancel(self):
        """Cancela execução."""
        self._cancel_event.set()
        self._paused = False


# Global instance
_agent: Optional[AutonomousAgent] = None
_agent_lock = threading.Lock()
_llm_client: Optional[LLMClient] = None


def _load_llm_config() -> dict:
    """Carrega configuração do LLM do config/api_keys.json ou env vars."""
    config = {
        "backend": os.getenv("AUTONOMOUS_LLM_BACKEND", "ollama"),
        "base_url": os.getenv("AUTONOMOUS_LLM_BASE_URL", "http://localhost:11434"),
        "model": os.getenv("AUTONOMOUS_LLM_MODEL", "llama3"),
        "api_key": os.getenv("AUTONOMOUS_LLM_API_KEY", ""),
        "timeout": int(os.getenv("AUTONOMOUS_LLM_TIMEOUT", "120")),
    }

    # Tenta carregar do api_keys.json
    try:
        api_config_path = Path(__file__).resolve().parent.parent / "config" / "api_keys.json"
        if api_config_path.exists():
            api_config = json.loads(api_config_path.read_text(encoding="utf-8"))
            if "autonomous_llm" in api_config:
                config.update(api_config["autonomous_llm"])
    except Exception:
        pass

    return config


def get_llm_client() -> LLMClient:
    """Retorna cliente LLM singleton."""
    global _llm_client
    if _llm_client is None:
        _llm_client = LLMClient(_load_llm_config())
    return _llm_client


def get_agent(
    llm_client: Optional[LLMClient] = None,
    tool_registry: Optional[dict] = None,
    memory=None,
    config: Optional[dict] = None
) -> AutonomousAgent:
    global _agent
    with _agent_lock:
        if _agent is None:
            if tool_registry is None or memory is None:
                raise ValueError("Primeira chamada requer tool_registry e memory")
            if llm_client is None:
                llm_client = get_llm_client()
            _agent = AutonomousAgent(llm_client, tool_registry, memory, config)
        return _agent


def shutdown_agent():
    global _agent
    with _agent_lock:
        if _agent:
            _agent.cancel()
            _agent = None


# Tool Handler
async def autonomous_agent_tool(
    parameters: dict,
    response=None,
    player=None,
    session_memory=None
) -> str:
    """
    Executa agente autônomo para objetivos complexos.

    Operações:
    - run: executa objetivo (requires: objective)
    - plan: apenas planeja, não executa
    - pause: pausa execução atual
    - resume: retoma execução pausada
    - cancel: cancela execução
    - status: mostra status do plano atual
    - config: configura LLM (backend, base_url, model, api_key)
    """
    params = parameters or {}
    op = params.get("operation", "run").lower()

    from main import get_jarvis_instance
    jarvis = get_jarvis_instance()

    if not jarvis:
        return "❌ Instância do JARVIS não disponível"

    if not hasattr(jarvis, '_action_loader'):
        return "❌ Action loader não disponível"

    agent = get_agent(
        llm_client=get_llm_client(),
        tool_registry=jarvis._action_loader._actions,
        memory=jarvis._memory if hasattr(jarvis, '_memory') else None,
    )

    if op == "config":
        # Atualiza config do LLM
        backend = params.get("backend")
        base_url = params.get("base_url")
        model = params.get("model")
        api_key = params.get("api_key")
        timeout = params.get("timeout")

        if backend:
            os.environ["AUTONOMOUS_LLM_BACKEND"] = backend
        if base_url:
            os.environ["AUTONOMOUS_LLM_BASE_URL"] = base_url
        if model:
            os.environ["AUTONOMOUS_LLM_MODEL"] = model
        if api_key:
            os.environ["AUTONOMOUS_LLM_API_KEY"] = api_key
        if timeout:
            os.environ["AUTONOMOUS_LLM_TIMEOUT"] = str(timeout)

        # Reinicializa cliente
        global _llm_client
        _llm_client = None
        get_llm_client()

        return f"✅ LLM configurado: backend={backend or 'ollama'}, model={model or 'llama3'}, url={base_url or 'http://localhost:11434'}"

    if op == "run":
        objective = params.get("objective", "").strip()
        if not objective:
            return "Forneça um objetivo (parâmetro 'objective')"

        # Atualiza config do agente se fornecido
        if "max_steps" in params:
            agent.max_steps = params["max_steps"]
        if "require_confirmation" in params:
            agent.require_confirmation = params["require_confirmation"]
        if "checkpoint_interval" in params:
            agent.checkpoint_interval = params["checkpoint_interval"]

        # Define callback de confirmação usando o confirm_gate
        # Para checkpoints do agente, usamos um callback simples que loga e continua
        # O usuário pode cancelar via comando de voz "cancelar agente" a qualquer momento
        def confirm(msg: str) -> bool:
            # Loga no HUD para o usuário ver
            if hasattr(jarvis, 'ui') and jarvis.ui:
                jarvis.ui.write_log(f"[Agente Autônomo] {msg}")
            # Por padrão continua (não bloqueia) - usuário pode cancelar via comando
            return True

        agent.set_confirmation_callback(confirm)

        # Executa em background
        asyncio.create_task(agent.run(objective))
        return f"🤖 Agente iniciado: '{objective}' — acompanhando progresso..."

    elif op == "plan":
        objective = params.get("objective", "").strip()
        if not objective:
            return "Forneça um objetivo (parâmetro 'objective')"

        plan = await agent.plan(objective)
        return f"📋 Plano gerado ({len(plan.steps)} passos):\n" + "\n".join(
            f"  {i+1}. {s.description} (tool: {s.tool})"
            for i, s in enumerate(plan.steps)
        )

    elif op == "pause":
        agent.pause()
        return "⏸️ Agente pausado. Use 'resume' para continuar."

    elif op == "resume":
        agent.resume()
        return "▶️ Agente retomado."

    elif op == "cancel":
        agent.cancel()
        return "🛑 Agente cancelado."

    elif op == "status":
        if agent.current_plan:
            plan = agent.current_plan
            completed = sum(1 for s in plan.steps if s.status == "completed")
            return f"📊 Status: {plan.status} — {completed}/{len(plan.steps)} passos\nObjetivo: {plan.objective}"
        return "Nenhum plano ativo."

    return "Operações: run(objective), plan(objective), pause, resume, cancel, status, config(backend, base_url, model, api_key, timeout)"


PLUGIN = {
    "name": "autonomous_agent",
    "description": "Executa objetivos complexos multi-etapa com planejamento automático, checkpoints e confirmação. Usa LLM local (Ollama/LM Studio/OpenAI-compatível). Operações: run(objective), plan(objective), pause, resume, cancel, status, config. Exemplo: 'Jarvis, organiza minha vida digital' → planeja + executa passos.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "operation": {"type": "STRING", "description": "run | plan | pause | resume | cancel | status | config"},
            "objective": {"type": "STRING", "description": "Objetivo em linguagem natural (run/plan)"},
            "max_steps": {"type": "INTEGER", "description": "Máximo de passos (default 20)"},
            "require_confirmation": {"type": "BOOLEAN", "description": "Pedir confirmação a cada checkpoint (default true)"},
            "checkpoint_interval": {"type": "INTEGER", "description": "Passos entre checkpoints (default 3)"},
            "backend": {"type": "STRING", "description": "ollama | lmstudio | openai | custom (config)"},
            "base_url": {"type": "STRING", "description": "URL base do LLM (config)"},
            "model": {"type": "STRING", "description": "Modelo a usar (config)"},
            "api_key": {"type": "STRING", "description": "API key se necessário (config)"},
            "timeout": {"type": "INTEGER", "description": "Timeout em segundos (config)"},
        },
        "required": ["operation"],
    },
    "handler": autonomous_agent_tool,
}


if __name__ == "__main__":
    import sys
    print("=== Teste Autonomous Agent ===")
    print("Requer instância do JARVIS rodando para teste completo.")


# Required by plugin loader
run = autonomous_agent_tool