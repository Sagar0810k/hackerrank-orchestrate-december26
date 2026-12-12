import json, csv, os, sys

sys.path.insert(0, 'code')
from data_layer import Dataset

ds = Dataset.load('dataset')
bundle = ds.case_evidence('case_52')

print('Bundle request deliveries:')
for dr in bundle.get('request', {}).get('deliveries', []):
    print(f'  Delivery: {dr.get("delivery_id")}')
    for sv in dr.get('selected_variants', []):
        print(f'    Selected variant: ad_variant_id={sv.get("ad_variant_id")}, scope={sv.get("scope", {}).get("scope_id")}')
        for av in sv.get('ad_variants', []):
            print(f'      ad_variant_id={av.get("ad_variant_id")}')

    for outcome in dr.get('outcomes', []):
        print(f'    Outcome: ad_variants={outcome.get("ad_variants", [])}, scope={outcome.get("scope", {}).get("scope_id")}, comparison={outcome.get("comparison", None)}')

print('\\nBundle outcomes:')
for ob in bundle.get('outcomes', []):
    print(f'  comparison: {ob.get("comparison")}')
    print(f'  ad_variants: {ob.get("ad_variants", [])}')

# Check output.csv case_52
with open('output.csv') as f:
    reader = csv.DictReader(f)
    for row in reader:
        if row['case_id'] == 'case_52':
            print('\\noutput.csv case_52:')
            print(f'  allocations_json: {row["allocations_json"]}')
            print(f'  decision_metrics_json: {row["decision_metrics_json"]}')
            print(f'  creative_recommendations_json: {row["creative_recommendations_json"]}')
            print(f'  comparisons_json: {row["comparisons_json"]}')
            print(f'  rationale: {row["rationale"][:80]}')
            break