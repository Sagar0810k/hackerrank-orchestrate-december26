import os
import hashlib
import zipfile

repo = r'C:\hackerrank-orchestrate-december26'
print('=== FINAL STATE CHECK ===')
print()

# Check required files
files = {
    'output.csv': os.path.join(repo, 'output.csv'),
    'code.zip': os.path.join(repo, 'code.zip'),
    'log.txt': os.path.join(repo, 'log.txt'),
    'evaluation/evaluation.md': os.path.join(repo, 'code', 'evaluation', 'evaluation.md'),
    'evaluation/usage_report.md': os.path.join(repo, 'code', 'evaluation', 'usage_report.md'),
    'agent-trace.zip': os.path.join(repo, 'agent-trace.zip'),
    'chat_transcript.zip': os.path.join(repo, 'chat_transcript.zip'),
}

expected_sha = "802269d7646aa6022a585439669619f25dc72534a52ce810c0e2c3b52349824d"
sha256_output = hashlib.sha256(open(files['output.csv'], 'rb').read()).hexdigest()
print(f'output.csv SHA-256: {sha256_output}')
print(f'  Expected: {expected_sha}')
print(f'  Match: {sha256_output == expected_sha}')
print()

for name, path in files.items():
    exists = os.path.exists(path)
    size = os.path.getsize(path) if exists else 0
    print(f'{name}: {"PRESENT" if exists else "MISSING"} ({size} bytes)')

print()
# Check traces
z = zipfile.ZipFile(files['agent-trace.zip'], 'r')
trace_entries = z.namelist()
print(f'agent-trace.zip: {len(trace_entries)} entries (expected 500)')

z2 = zipfile.ZipFile(files['chat_transcript.zip'], 'r')
chat_entries = z2.namelist()
print(f'chat_transcript.zip: {len(chat_entries)} entries (expected 2: log.txt, agent-trace.zip)')
print(f'  Entries: {chat_entries}')