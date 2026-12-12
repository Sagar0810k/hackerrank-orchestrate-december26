#!/usr/bin/env python
"""Ponytail-suite audit of the HackerRank Orchestrate December 2026 project.

Applies ponytail-suite principles: read task+code, minimal changes, no unnecessary
abstraction, deletion > addition, root-cause bug fixes, trivial checks ok,
no cutting corners at boundaries, end with what was skipped/risks.
"""

import os, hashlib, zipfile, glob, subprocess, json

REPO = r'C:\hackerrank-orchestrate-december26'
CODE = os.path.join(REPO, 'code')
DATA = os.path.join(REPO, 'dataset')
OUTPUT = os.path.join(REPO, 'output.csv')
LOG = os.path.join(REPO, 'log.txt')

print('='*60)
print('PONYTAIL-SUITE AUDIT: HackerRank Orchestrate Dec 2026')
print('='*60)

# 1. Read task and code: list every place change must reach
print('\n--- 1. SCOPE: places any fix must reach ---')

# Read all Python files in code/
py_files = glob.glob(os.path.join(CODE, '**/*.py'), recursive=True)
print(f'Python files in code/: {len(py_files)}')
for f in sorted(py_files):
    rel = os.path.relpath(f, CODE)
    print(f'  {rel}')

# Check key files content briefly
for key in ['main.py', 'agent.py', 'decision.py', 'data_layer.py']:
    path = os.path.join(CODE, key)
    if os.path.exists(path):
        with open(path) as fh:
            lines = fh.readlines()
        print(f'\n  {key}: {len(lines)} lines, first: {lines[0].strip()[:80]}')

# 2. Take first working option: verify output.csv reproduces
print('\n--- 2. FIRST WORKING OPTION: reproducibility ---')
with open(OUTPUT, 'rb') as f:
    orig_sha = hashlib.sha256(f.read()).hexdigest()
print(f'  output.csv SHA-256: {orig_sha}')

# Extract code.zip and regenerate
import tempfile, shutil
tmpdir = tempfile.mkdtemp()
with zipfile.ZipFile(os.path.join(REPO, 'code.zip'), 'r') as zf:
    zf.extractall(tmpdir)

# Run main.py
result = subprocess.run(
    ['python', 'main.py', '--dataset', DATA, '--output', os.path.join(tmpdir, 'out.csv')],
    cwd=tmpdir, capture_output=True, text=True
)
reg_sha = None
out_path = os.path.join(tmpdir, 'out.csv')
if os.path.exists(out_path):
    with open(out_path, 'rb') as f:
        reg_sha = hashlib.sha256(f.read()).hexdigest()
print(f'  Regenerated SHA-256: {reg_sha}')
print(f'  Match: {orig_sha == reg_sha}')

# List what code.zip actually contains (minimal check)
with zipfile.ZipFile(os.path.join(REPO, 'code.zip'), 'r') as zf:
    names = zf.namelist()
    key_entries = [n for n in names if n.endswith(('.py', '.md', '.csv'))]
print(f'  code.zip key entries: {len(key_entries)}')
print(f'  Key entries: {key_entries[:20]}')

shutil.rmtree(tmpdir)

# 3. No unnecessary abstraction: check for over-engineering
print('\n--- 3. ABSTRACTION CHECK: deletion > addition ---')

# Check if there are any wrapper layers beyond what's needed
# Check main.py for minimal logic
with open(os.path.join(CODE, 'main.py')) as f:
    main_content = f.read()
    
# Check for unnecessary complexity
complexity_indicators = ['class ', 'def ', 'import ', 'subprocess', 'threading']
found = [ind for ind in complexity_indicators if ind in main_content]
print(f'  main.py complexity markers: {found}')

# Check agent.py structure
with open(os.path.join(CODE, 'agent.py')) as f:
    agent_content = f.read()
agent_classes = agent_content.count('class ')
agent_defs = agent_content.count('def ')
print(f'  agent.py: {agent_classes} classes, {agent_defs} functions')

# Check decision.py
with open(os.path.join(CODE, 'decision.py')) as f:
    decision_content = f.read()
decision_defs = decision_content.count('def ')
print(f'  decision.py: {decision_defs} functions')

# 4. Bug fix: grep all callers, fix root cause once
print('\n--- 4. BUG ROOT CAUSE: validate_row shared logic ---')

# Check if evaluation imports validate_row from agent (self-validating issue)
eval_main = os.path.join(CODE, 'evaluation', 'main.py')
if os.path.exists(eval_main):
    with open(eval_main) as f:
        eval_content = f.read()
    # Check if it imports validate_row from agent
    has_import = 'from agent import' in eval_content or 'from .agent import' in eval_content
    print(f'  evaluation/main.py imports from agent: {has_import}')
    if has_import:
        print('  >> ISSUE: evaluator is self-validating, cannot independently fail agent')

# Check all files that import validate_row
for py in py_files:
    try:
        with open(py) as f:
            content = f.read()
        if 'validate_row' in content:
            rel = os.path.relpath(py, CODE)
            print(f'  {rel} uses validate_row')
    except:
        pass

# 5. Non-trivial logic gets small test/self-check
print('\n--- 5. TEST COVERAGE ---')
test_files = glob.glob(os.path.join(CODE, 'tests', '*.py'), recursive=True)
print(f'  Test files: {len(test_files)}')
for tf in sorted(test_files):
    with open(tf) as f:
        content = f.read()
    name = os.path.basename(tf)
    # Count test functions
    n_tests = content.count('def test_')
    n_asserts = content.count('assert ')
    print(f'  {name}: {n_tests} test functions, ~{n_asserts} asserts')

# Run the test suite
print('\n  Running test suite...')
result = subprocess.run(
    ['python', '-m', 'pytest', 'tests/', '-v'],
    cwd=os.path.join(CODE, 'tests'),
    capture_output=True, text=True
)
# We need to be in the right directory
os.chdir(CODE)
result = subprocess.run(
    ['python', '-m', 'pytest', 'tests/', '-v', '--tb=short'],
    capture_output=True, text=True
)
print('  STDOUT:', result.stdout[:500])
print('  STDERR:', result.stderr[:500])
print(f'  RC: {result.returncode}')

# 6. Never cut validation at trust boundaries
print('\n--- 6. TRUST BOUNDARIES ---')

# Check for secrets/tokens in code
import re
secret_patterns = ['sk-', 'OPENAI_', 'ANTHROPIC_', 'GEMINI_', 'api_key', 'secret_key']
found_secrets = []
for py in py_files:
    try:
        with open(py) as f:
            content = f.read()
        for pat in secret_patterns:
            if pat in content.upper():
                rel = os.path.relpath(py, CODE)
                if rel not in found_secrets:
                    found_secrets.append(rel)
    except:
        pass

if found_secrets:
    print(f'  Files with potential secret patterns: {found_secrets}')
else:
    print('  No secret patterns found in code files')

# Check usage_report.md for honest accounting
usage_md = os.path.join(CODE, 'evaluation', 'usage_report.md')
if os.path.exists(usage_md):
    with open(usage_md) as f:
        usage_content = f.read()
    print(f'  usage_report.md mentions 0 calls/tokens: {"0" in usage_content and "calls" in usage_content.lower()}')

# 7. What was skipped / risks
print('\n--- 7. WHAT WAS SKIPPED / RISKS ---')

# Known limitations from notes.md / evaluation.md
print('  Known limitations (from notes.md/evaluation.md):')
print('    • Purely visual discriminators — no OCR/vision/API key')
print('    • Multi-delivery pooling unverifiable — 10 scored pairs, no sample precedent')
print('    • Templated prose — 31 tie cases partly resolved via headroom/outcomes/IDs')
print('    • Evaluator is self-validating — imports validate_row from agent.py')
print('    • Agent-ness score: 2/10 (SKEPTIC) — pipeline not agent')

print('  Risks:')
print('    • Deadline: Dec 13 13:30 UTC AI interview')
print('    • MCP upload requires user confirmation')
print('    • Hidden cases may have different question vocabulary')
print('    • Creative tie-break prioritizes creative over secondary headroom')
print('    • No incremental CSV write for resume capability')

print('\n' + '='*60)
print('AUDIT COMPLETE')
print('='*60)