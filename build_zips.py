import os
import zipfile
import shutil

REPO = r'C:\\hackerrank-orchestrate-december26'
TRACES_DIR = os.path.join(REPO, 'code', 'evaluation', 'traces')
AGENT_TRACE_DIR = os.path.join(REPO, 'agent-trace')
OPENCODE_TRACE_DIR = os.path.join(AGENT_TRACE_DIR, 'opencode')
LOG_TXT = os.path.join(REPO, 'log.txt')

# Clean up and create agent-trace directory
if os.path.exists(AGENT_TRACE_DIR):
    shutil.rmtree(AGENT_TRACE_DIR)
os.makedirs(OPENCODE_TRACE_DIR, exist_ok=True)

# Copy all 500 trace files from code/evaluation/traces to agent-trace/opencode/
trace_files = sorted([f for f in os.listdir(TRACES_DIR) if f.startswith('case_') and f.endswith('.json')])
print(f'Copying {len(trace_files)} trace files...')
for i, tf in enumerate(trace_files):
    src = os.path.join(TRACES_DIR, tf)
    dst = os.path.join(OPENCODE_TRACE_DIR, tf)
    shutil.copy2(src, dst)
    if (i+1) % 100 == 0:
        print(f'  Copied {i+1}/{len(trace_files)}')

# Also copy log.txt to the repo root for chat_transcript.zip
# log.txt should already be at repo root

# Create agent-trace.zip
zip_path = os.path.join(REPO, 'agent-trace.zip')
with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zf:
    for root, dirs, files in os.walk(AGENT_TRACE_DIR):
        for file in files:
            file_path = os.path.join(root, file)
            arcname = os.path.relpath(file_path, REPO)
            zf.write(file_path, arcname)
print(f'Created agent-trace.zip with {sum(1 for _ in zipfile.ZipFile(zip_path, "r").namelist())} entries')

# Create chat_transcript.zip containing log.txt and agent-trace.zip
chat_zip_path = os.path.join(REPO, 'chat_transcript.zip')
with zipfile.ZipFile(chat_zip_path, 'w', zipfile.ZIP_DEFLATED) as zf:
    # Add log.txt
    zf.write(LOG_TXT, 'log.txt')
    # Add agent-trace.zip (as a file entry, not recursing)
    zf.write(zip_path, 'agent-trace.zip')
print(f'Created chat_transcript.zip')

# Verify
print('\n--- Verification ---')
print('agent-trace.zip entries:')
with zipfile.ZipFile(zip_path, 'r') as zf:
    for name in zf.namelist()[:10]:
        print(f'  {name}')
    print(f'  ... total: {len(zf.namelist())} entries')

print('chat_transcript.zip entries:')
with zipfile.ZipFile(chat_zip_path, 'r') as zf:
    for name in zf.namelist():
        print(f'  {name}')