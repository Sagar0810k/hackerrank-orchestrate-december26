import zipfile, os, tempfile, shutil, subprocess, re, json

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
    # Show all FAIL lines with reasons
    fail_pattern = r'- case_(\d+): FAIL \(funded placements: (\d+), tool calls: (\d+), (.{0,200})\)'
    for m in re.findall(fail_pattern, content):
        case_id = m[0]
        funded = m[1]
        tool_calls = m[2]
        reason = m[3]
        print(f'case_{case_id}: funded={funded}, tool_calls={tool_calls}, reason={reason[:200]}')

shutil.rmtree(tmpdir)