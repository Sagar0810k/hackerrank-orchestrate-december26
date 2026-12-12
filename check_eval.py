import zipfile, os, tempfile, shutil, subprocess, re

# Extract code.zip to temp, run evaluator, check results
tmpdir = tempfile.mkdtemp()
with zipfile.ZipFile('code.zip', 'r') as z:
    z.extractall(tmpdir)

# Copy dataset
if not os.path.exists(os.path.join(tmpdir, 'dataset')):
    shutil.copytree('dataset', os.path.join(tmpdir, 'dataset'))

# Run evaluator
result = subprocess.run(
    ['python', 'evaluation\\main.py', '--dataset', '.', '--output', 'output.csv', '--traces', 'code\\evaluation\\traces'],
    cwd=tmpdir, capture_output=True, text=True
)
print('RC:', result.returncode)
if result.stdout:
    print('STDOUT:', result.stdout[:1000])
if result.stderr:
    print('STDERR:', result.stderr[:1000])

# Read evaluation.md
eval_path = os.path.join(tmpdir, 'evaluation.md')
if os.path.exists(eval_path):
    with open(eval_path) as f:
        content = f.read()
    # Count PASS/FAIL
    pass_matches = re.findall(r'- case_\d+: PASS', content)
    fail_matches = re.findall(r'- case_\d+: FAIL', content)
    print(f'\\nPASS count: {len(pass_matches)}')
    print(f'FAIL count: {len(fail_matches)}')
    # Show first few FAIL lines
    fail_lines = re.findall(r'- case_\d+: FAIL \(funded placements: \d+, tool calls: \d+, .{0,100}\)', content)
    for line in fail_lines[:5]:
        print('  FAIL:', line)

shutil.rmtree(tmpdir)