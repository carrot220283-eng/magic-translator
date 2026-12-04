import sys, copy
sys.path.insert(0, ".")
from mt import llm

cfg = llm.load_config()
cat = llm.load_catalog(cfg)
print("catalog size:", len(cat) if cat else "(none)")

def chain(c, stage):
    return [(x["model"], x.get("mode")) for x in llm.candidates(c, stage)]

print("1) translate chain (current config):", chain(cfg, "translate"))
print("   transcribe chain:", chain(cfg, "transcribe"))
print("   glossary chain:", chain(cfg, "glossary"))

# 2) --set style override: swap translate primary to another model
c2 = copy.deepcopy(cfg)
c2["stages"]["translate"]["model"] = "qwen3.7-flash"
print("2) after --set translate=qwen3.7-flash:", chain(c2, "translate"))

# 3) primary not in catalog -> filtered out, fallback chain takes over
c3 = copy.deepcopy(cfg)
c3["stages"]["translate"]["model"] = "totally-bogus-model-xyz"
print("3) bogus primary -> resolved chain:", chain(c3, "translate"))

# 4) REAL runtime fallback: bogus primary, cheap fallback, one live call
c4 = copy.deepcopy(cfg)
c4["stages"]["glossary"]["model"] = "totally-bogus-model-xyz"
c4["stages"]["glossary"]["fallbacks"] = ["qwen-flash"]
txt, used = llm.chat(c4, "glossary",
                     [{"role": "user", "content": "Reply with the single word: OK"}],
                     usage_path="work/_replace_test_usage.jsonl", tag="fallback-test")
print("4) live call with bogus primary -> answered by:", used, "| reply:", txt.strip()[:20])
print("ALL REPLACEABILITY CHECKS DONE")