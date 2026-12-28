"""临时脚本：探查 MS API 定义与引用接口返回结构"""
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

    # 1. 查询 API 定义列表第一页
    print("=== API Definition List ===")
    result = client.get_definition_list(PROJECT_ID, page=1, page_size=5)
    print(json.dumps(result, ensure_ascii=False, indent=2)[:2000])

    if result and result.get("data", {}).get("listObject"):
        defs = result["data"]["listObject"]
        print("\n=== First 3 definitions (key fields) ===")
        for d in defs[:3]:
            print(json.dumps({
                "id": d.get("id"),
                "name": d.get("name"),
                "protocol": d.get("protocol"),
                "method": d.get("method"),
                "path": d.get("path"),
                "modulePath": d.get("modulePath"),
                "scenarioTotal": d.get("scenarioTotal"),
            }, ensure_ascii=False, indent=2))

        # 2. 查询第一个定义的场景引用
        first_id = defs[0].get("id")
        print("\n=== References for definition {} ===".format(first_id))
        for ref_type in ("Copy", "REF"):
            refs = client.get_definition_reference(first_id, PROJECT_ID, ref_type=ref_type, page=1, page_size=5)
            print("\n-- refType={} --".format(ref_type))
            print(json.dumps(refs, ensure_ascii=False, indent=2)[:1500])


if __name__ == "__main__":
    main()
