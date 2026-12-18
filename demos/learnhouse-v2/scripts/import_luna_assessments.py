"""Create two unpublished drafts from saved Luna results on a local V2 instance."""
import argparse
from getpass import getpass
import json

from import_java_chapter_demo import LocalClient, PREFIX, ROOT


def import_drafts(client, course_id, source_version, version="luna-20261216"):
    path = f"{PREFIX}/courses/{course_id}"
    if version not in ("luna-20261216", "luna-20261217"):
        raise ValueError("未知题稿版本")
    groups = json.loads((ROOT / f"deliverables/03-demo/java-mixed-assessments-{version}.json")
                        .read_text(encoding="utf8"))["groups"]
    for group in groups:
        course = client.call("GET", path)
        points = [p["id"] for p in course["knowledge_points"] if p["code"] == "java.condition"]
        if len(points) != 1:
            raise ValueError("课程须有唯一的 java.condition 知识点")
        title = ("Luna 逐题 · " if version == "luna-20261217" else "Luna · ") + group["title"]
        if any(r["title"] == title for r in course["resources"]):
            raise ValueError(f"同名资源已存在，请核对后再操作：{title}")
        task = client.call("POST", path + "/generation-runs", {
            "source_version_id": source_version, "policy_version_id": course["policy_version_id"],
            "mode": "rule_template", "saved_assessment": version,
            "assessment": group["assessment"], "knowledge_point_ids": points,
            "requirement": "导入 Luna 题稿整理版，等待教师复核", "budget_limit": 0, "max_attempts": 1,
        }, etag=course["etag"])
        yield title, task["result_refs"]["resource_id"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--course-id", type=int, required=True)
    parser.add_argument("--source-version", required=True)
    parser.add_argument("--email", required=True)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--version", choices=["luna-20261216", "luna-20261217"], default="luna-20261216")
    args = parser.parse_args()
    if not args.execute:
        print("将导入两份待审核草稿，不调用模型，不发布或布置。")
    else:
        local = LocalClient("http://127.0.0.1:8138")
        local.call("POST", "/api/v1/auth/login", {
            "username": args.email, "password": getpass("教师密码："), "org_slug": "default",
        }, form=True)
        for title, resource in import_drafts(local, args.course_id, args.source_version, args.version):
            print(title, resource)
