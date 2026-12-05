import json
import urllib.request

req = urllib.request.Request("http://localhost:8501/api/ask", data=b'{"text":"What is 12 * 850?"}',
                             headers={"Content-Type": "application/json"})
with urllib.request.urlopen(req, timeout=15) as response:
    result = json.load(response)
assert result["answer"] == "10200" and result["model_calls"] == 0, result
print("Calculator HTTP smoke passed")
