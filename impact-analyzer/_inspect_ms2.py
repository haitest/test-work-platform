"""临时脚本：统计 API 定义协议分布与路径样例"""
import json
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from metersphere.client import MeterSphereClient

BASE_URL = "http://metersphere.test.uupt.com:8081"
ACCESS_KEY = "WImoSIRRmKecj0iW"
SECRET_KEY = "q5jgdjxz8jD78AMs"
PROJECT_ID = "170dcb2c-26f5-4973-966c-bcf073775e6f"


def main():
    client = MeterSphereClient(BASE_URL, ACCESS_KEY, SECRET_KEY)
    defs = client.get_all_definitions(PROJECT_ID)

    protocols = {}
    path_samples = []
    for d in defs:
        p = d.get("protocol", "UNKNOWN")
        protocols[p] = protocols.get(p, 0) + 1
        if len(path_samples) < 10:
            path_samples.append({
                "protocol": p,
                "method": d.get("method"),
                "path": d.get("path"),
                "name": d.get("name"),
            })

    print("Total definitions:", len(defs))
    print("Protocol distribution:", json.dumps(protocols, ensure_ascii=False, indent=2))
    print("Path samples:")
    print(json.dumps(path_samples, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
