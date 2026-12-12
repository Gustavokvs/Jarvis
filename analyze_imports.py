#!/usr/bin/env python3
"""
Import Analysis Script for Ramma Project
Analyzes all Python files for:
1. Duplicate imports
2. Unused imports
3. Heavy imports that could be lazy-loaded
4. Missing dependencies
5. Circular import risks
"""

import ast
import json
import os
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Set, Tuple

# Heavy imports that should be lazy-loaded if possible
HEAVY_IMPORTS = {
    'playwright', 'pyautogui', 'opencv-python', 'cv2', 'mss',
    'pillow', 'PIL', 'yt-dlp', 'pdfplumber', 'PyPDF2',
    'python-docx', 'openpyxl', 'pydub', 'mediapipe',
    'pandas', 'numpy', 'torch', 'tensorflow', 'transformers',
    'faster-whisper', 'whisper', 'piper-tts', 'google-api-python-client',
    'google-auth-oauthlib', 'tinytuya', 'paho-mqtt',
    'pygetwindow', 'pywinauto', 'comtypes', 'pycaw',
    'win10toast', 'pywin32', 'wmi', 'pynvml',
    'ddgs', 'duckduckgo-search', 'requests', 'beautifulsoup4',
    'sounddevice', 'google-genai', 'httpx',
    'fastapi', 'uvicorn', 'cryptography', 'python-multipart', 'qrcode',
}

# Standard library modules (to filter out)
STDLIB_MODULES = {
    'asyncio', 'os', 're', 'threading', 'time', 'json', 'sys',
    'traceback', 'unicodedata', 'importlib', 'gc', 'concurrent',
    'contextlib', 'datetime', 'pathlib', 'typing', 'platform',
    'subprocess', 'math', 'random', 'string', 'io', 'warnings',
    'dataclasses', 'inspect', 'functools', 'itertools', 'collections',
    'hashlib', 'base64', 'urllib', 'http', 'email', 'html', 'xml',
    'csv', 'sqlite3', 'pickle', 'copy', 'enum', 'fractions', 'decimal',
    'numbers', 'statistics', 'uuid', 'ipaddress', 'socket', 'ssl',
    'selectors', 'signal', 'mmap', 'ctypes', 'colorsys', 'textwrap',
    'logging', 'argparse', 'getopt', 'getpass', 'shlex', 'cmd',
    'shutil', 'tempfile', 'glob', 'fnmatch', 'linecache', 'codecs',
    'locale', 'calendar', 'timeit', 'profile', 'pstats', 'cProfile',
    'faulthandler', 'tracemalloc', 'zoneinfo', 'graphlib', 'tomllib',
}

# Known project modules
PROJECT_MODULES = {
    'core', 'actions', 'plugins', 'providers', 'config', 'dashboard', 'memory',
    'ui', 'main', 'modo_dev', 'setup', 'test_sleep_mode', 'test_whatsapp_cdp',
    'abrir_brave_cdp',
}

class ImportVisitor(ast.NodeVisitor):
    """AST visitor to extract imports from Python files."""

    def __init__(self, file_path: str):
        self.file_path = file_path
        self.imports: List[Dict[str, Any]] = []
        self.used_names: Set[str] = set()
        self.defined_names: Set[str] = set()

    def visit_Import(self, node: ast.Import):
        for alias in node.names:
            self.imports.append({
                'type': 'import',
                'module': alias.name,
                'alias': alias.asname,
                'lineno': node.lineno,
                'full_name': alias.name
            })
            # Track the imported name as potentially used
            name = alias.asname or alias.name.split('.')[0]
            self.defined_names.add(name)
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom):
        module = node.module or ''
        for alias in node.names:
            full_name = f"{module}.{alias.name}" if module else alias.name
            self.imports.append({
                'type': 'from',
                'module': module,
                'name': alias.name,
                'alias': alias.asname,
                'lineno': node.lineno,
                'full_name': full_name
            })
            # Track the imported name as potentially used
            name = alias.asname or alias.name
            self.defined_names.add(name)
        self.generic_visit(node)

    def visit_Name(self, node: ast.Name):
        if isinstance(node.ctx, ast.Load):
            self.used_names.add(node.id)
        elif isinstance(node.ctx, ast.Store):
            self.defined_names.add(node.id)
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute):
        # Track attribute access (e.g., module.function)
        if isinstance(node.value, ast.Name):
            self.used_names.add(node.value.id)
        self.generic_visit(node)


def extract_imports(file_path: Path) -> Tuple[List[Dict], Set[str], Set[str]]:
    """Extract all imports from a Python file."""
    try:
        content = file_path.read_text(encoding='utf-8')
        tree = ast.parse(content, filename=str(file_path))
        visitor = ImportVisitor(str(file_path))
        visitor.visit(tree)
        return visitor.imports, visitor.used_names, visitor.defined_names
    except Exception as e:
        print(f"Error parsing {file_path}: {e}", file=sys.stderr)
        return [], set(), set()


def analyze_project(root_path: Path) -> Dict[str, Any]:
    """Analyze all Python files in the project."""
    python_files = list(root_path.rglob("*.py"))
    # Filter out .venv, __pycache__, .ruff_cache
    python_files = [
        f for f in python_files
        if '.venv' not in f.parts and '__pycache__' not in f.parts
        and '.ruff_cache' not in f.parts and '.git' not in f.parts
    ]

    print(f"Analyzing {len(python_files)} Python files...")

    # Collect all imports
    all_imports: Dict[str, List[Dict]] = defaultdict(list)  # file -> imports
    file_used_names: Dict[str, Set[str]] = {}
    file_defined_names: Dict[str, Set[str]] = {}
    module_to_files: Dict[str, List[str]] = defaultdict(list)  # module -> files that import it

    for file_path in python_files:
        rel_path = file_path.relative_to(root_path)
        imports, used_names, defined_names = extract_imports(file_path)
        all_imports[str(rel_path)] = imports
        file_used_names[str(rel_path)] = used_names
        file_defined_names[str(rel_path)] = defined_names

        for imp in imports:
            module = imp.get('module', '')
            if imp['type'] == 'import':
                module_to_files[imp['module']].append(str(rel_path))
            elif imp['type'] == 'from':
                module_to_files[module].append(str(rel_path))

    # Analyze duplicates
    duplicates = find_duplicates(all_imports)

    # Analyze unused imports
    unused = find_unused_imports(all_imports, file_used_names, file_defined_names)

    # Analyze heavy imports
    heavy = find_heavy_imports(all_imports)

    # Analyze missing dependencies
    missing = find_missing_dependencies(all_imports)

    # Analyze circular imports
    circular = find_circular_imports(all_imports, module_to_files, root_path)

    return {
        'duplicates': duplicates,
        'unused_imports': unused,
        'heavy_imports': heavy,
        'missing_dependencies': missing,
        'circular_import_risks': circular,
        'summary': {
            'total_files': len(python_files),
            'total_imports': sum(len(v) for v in all_imports.values()),
            'unique_modules': len(module_to_files),
        }
    }


def find_duplicates(all_imports: Dict[str, List[Dict]]) -> List[Dict]:
    """Find duplicate imports within the same file."""
    duplicates = []

    for file_path, imports in all_imports.items():
        # Group by module/name
        seen: Dict[str, List[Dict]] = defaultdict(list)
        for imp in imports:
            key = f"{imp['type']}:{imp.get('module', '')}.{imp.get('name', imp.get('module', ''))}"
            seen[key].append(imp)

        for key, imps in seen.items():
            if len(imps) > 1:
                # Check if they're truly duplicates (same alias or no alias)
                for i in range(len(imps)):
                    for j in range(i + 1, len(imps)):
                        if imps[i].get('alias') == imps[j].get('alias'):
                            duplicates.append({
                                'file': file_path,
                                'module': imps[i].get('module', imps[i].get('name', '')),
                                'name': imps[i].get('name', ''),
                                'lines': [imps[i]['lineno'], imps[j]['lineno']],
                                'type': 'exact_duplicate'
                            })

    return duplicates


def find_unused_imports(
    all_imports: Dict[str, List[Dict]],
    file_used_names: Dict[str, Set[str]],
    file_defined_names: Dict[str, Set[str]]
) -> List[Dict]:
    """Find potentially unused imports."""
    unused = []

    for file_path, imports in all_imports.items():
        used = file_used_names.get(file_path, set())
        defined = file_defined_names.get(file_path, set())

        for imp in imports:
            if imp['type'] == 'import':
                name = imp.get('alias') or imp['module'].split('.')[0]
            else:
                name = imp.get('alias') or imp['name']

            # Check if the imported name is used
            if name not in used and name not in defined:
                # Skip common patterns that are intentionally "unused" at module level
                if is_intentionally_unused(imp, file_path):
                    continue

                unused.append({
                    'file': file_path,
                    'module': imp.get('module', ''),
                    'name': imp.get('name', imp.get('module', '')),
                    'alias': imp.get('alias'),
                    'line': imp['lineno'],
                    'type': 'potentially_unused'
                })

    return unused


def is_intentionally_unused(imp: Dict, file_path: str) -> bool:
    """Check if an import is intentionally unused (side effects, registration, etc.)."""
    module = imp.get('module', '')
    name = imp.get('name', '')

    # Common patterns that are intentionally imported for side effects
    side_effect_patterns = [
        # PyQt6 QtMultimediaWidgets - side effect of registering video item
        ('PyQt6.QtMultimediaWidgets', 'QGraphicsVideoItem'),
        # Plugin registration
        ('core.plugin_loader', 'discover_plugins'),
        ('core.action_loader', 'discover_actions'),
        # Type hints that are only used in annotations
    ]

    for mod, n in side_effect_patterns:
        if module == mod and name == n:
            return True

    # Imports used only in type annotations (Python 3.10+ with from __future__ import annotations)
    # These won't appear in used_names but are still needed
    if 'TYPE_CHECKING' in file_path:
        return True

    return False


def find_heavy_imports(all_imports: Dict[str, List[Dict]]) -> List[Dict]:
    """Find heavy imports that could be lazy-loaded."""
    heavy = []

    for file_path, imports in all_imports.items():
        for imp in imports:
            module = imp.get('module', '')
            name = imp.get('name', '')

            # Check if it's a known heavy import
            full_name = f"{module}.{name}" if module else name
            base_module = module.split('.')[0] if module else name.split('.')[0]

            if base_module in HEAVY_IMPORTS or name in HEAVY_IMPORTS or full_name in HEAVY_IMPORTS:
                # Check if it's already lazy-loaded (using LazyModule pattern)
                if not is_lazy_loaded(file_path, imp):
                    heavy.append({
                        'file': file_path,
                        'module': module,
                        'name': name,
                        'line': imp['lineno'],
                        'suggestion': f"Consider lazy-loading {base_module} using core.lazyimport.LazyModule"
                    })

    return heavy


def is_lazy_loaded(file_path: str, imp: Dict) -> bool:
    """Check if an import is already using lazy loading pattern."""
    # This would require checking the file content for LazyModule usage
    # For now, we'll do a simple check
    try:
        content = Path(file_path).read_text(encoding='utf-8')
        module = imp.get('module', '')
        name = imp.get('name', '')
        base = module.split('.')[0] if module else name.split('.')[0]

        # Check for LazyModule pattern
        if f'LazyModule("{base}"' in content or f"LazyModule('{base}'" in content:
            return True
        if f'{base} = LazyModule' in content:
            return True
        if f'installed("{base}"' in content or f"installed('{base}'" in content:
            return True
    except Exception:
        pass
    return False


def find_missing_dependencies(all_imports: Dict[str, List[Dict]]) -> List[Dict]:
    """Find imports that might be missing from requirements.txt."""
    missing = []

    # Load requirements.txt
    req_path = Path("D:/Projetos/Ramma/requirements.txt")
    required_packages = set()
    if req_path.exists():
        content = req_path.read_text(encoding='utf-8')
        for line in content.split('\n'):
            line = line.strip()
            if line and not line.startswith('#'):
                # Extract package name
                pkg = line.split('>=')[0].split('==')[0].split('<')[0].split(';')[0].strip()
                pkg = pkg.replace('-', '_').lower()
                required_packages.add(pkg)

    # Also check pyproject.toml
    pyproject_path = Path("D:/Projetos/Ramma/pyproject.toml")
    if pyproject_path.exists():
        content = pyproject_path.read_text(encoding='utf-8')
        # Simple extraction
        import re
        for match in re.finditer(r'"([^"]+)"', content):
            pkg = match.group(1).split('>=')[0].split('==')[0].split('<')[0].strip()
            pkg = pkg.replace('-', '_').lower()
            required_packages.add(pkg)

    for file_path, imports in all_imports.items():
        for imp in imports:
            module = imp.get('module', '')
            name = imp.get('name', '')
            base = module.split('.')[0] if module else name.split('.')[0]
            base_lower = base.replace('-', '_').lower()

            # Skip stdlib and project modules
            if base in STDLIB_MODULES or base in PROJECT_MODULES:
                continue

            # Check if in requirements
            if base_lower not in required_packages:
                # Check if it's a known optional/conditional import
                if not is_conditional_import(file_path, imp):
                    missing.append({
                        'file': file_path,
                        'module': module,
                        'name': name,
                        'line': imp['lineno'],
                        'package': base,
                        'type': 'missing_from_requirements'
                    })

    return missing


def is_conditional_import(file_path: str, imp: Dict) -> bool:
    """Check if an import is conditional (in try/except)."""
    try:
        content = Path(file_path).read_text(encoding='utf-8')
        lines = content.split('\n')
        line_idx = imp['lineno'] - 1

        # Check surrounding lines for try/except
        start = max(0, line_idx - 5)
        end = min(len(lines), line_idx + 2)
        context = '\n'.join(lines[start:end])

        return 'try:' in context and 'except' in context
    except Exception:
        return False


def find_circular_imports(
    all_imports: Dict[str, List[Dict]],
    module_to_files: Dict[str, List[str]],
    root_path: Path
) -> List[Dict]:
    """Find potential circular import risks."""
    circular = []

    # Build import graph: file -> files it imports from (project modules only)
    file_imports: Dict[str, Set[str]] = defaultdict(set)

    for file_path, imports in all_imports.items():
        for imp in imports:
            module = imp.get('module', '')
            if not module:
                continue

            base_module = module.split('.')[0]

            # Only consider project modules
            if base_module in PROJECT_MODULES or base_module in {'actions', 'plugins', 'providers', 'core', 'memory', 'config', 'dashboard'}:
                # Find which file this module corresponds to
                module_path = root_path / module.replace('.', '/')
                if module_path.is_dir():
                    module_path = module_path / '__init__.py'
                elif not module_path.suffix:
                    module_path = module_path.with_suffix('.py')

                if module_path.exists():
                    try:
                        rel_module_path = module_path.relative_to(root_path)
                        file_imports[file_path].add(str(rel_module_path))
                    except ValueError:
                        pass

    # Detect cycles using DFS
    def has_cycle(start: str, current: str, visited: Set[str], path: List[str]) -> List[str]:
        if current in visited:
            if current == start and len(path) > 1:
                return path + [current]
            return []

        visited.add(current)
        for next_file in file_imports.get(current, []):
            result = has_cycle(start, next_file, visited.copy(), path + [current])
            if result:
                return result
        return []

    for file_path in file_imports:
        cycle = has_cycle(file_path, file_path, set(), [])
        if cycle:
            circular.append({
                'cycle': cycle,
                'type': 'circular_import'
            })

    return circular


def main():
    root_path = Path("D:/Projetos/Ramma")
    results = analyze_project(root_path)

    # Output as JSON
    print(json.dumps(results, indent=2, ensure_ascii=False))


if __name__ == '__main__':
    main()