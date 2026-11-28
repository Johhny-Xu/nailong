"""Build the human-readable reference from the installed game's fact snapshot."""
import json
from pathlib import Path
import knowledge


def generate():
    root = Path(__file__).resolve().parents[1]
    data = json.loads((root / "tournament/piece_catalog.json").read_text(encoding="utf-8"))
    knowledge.install(data["pieces"])
    lines = ["# 道具机制 · 代码与预制件核实图鉴", "", "核实日期：2026-10-23。覆盖本机游戏 `/pieces` 返回的全部 104 个条目，包括关卡件和变体。", "", "说明来自 `decomp/full/` 对应脚本；尺寸、朝向、附着要求、强度和周期来自运行中的游戏预制件。代码核实不等于逐件完成物理实测，参数也会受到游戏修饰器影响。", "", "模型每次只收到本箱选项和地图上已出现的机关说明。`name` 保留 API 内部名称，不能用中文别名调用 `/place`。", "", "几个关键更正：干草垛是静态平台；木桶没有自行滚动机制；Cannon 是人体大炮；喷漆执行染色而非普通炸弹拆除；Floating Platform 会移动；秒表使用全局慢动作源，但与 Arena 时间控制叠加后的表现仍须实测。", "", "| API 名称 | 中文说明 | 作用 | 注意 | 尺寸 | 核实依据 |", "|---|---|---|---|---|---|"]
    for item in data["pieces"]:
        info = knowledge.describe(item)
        fields = [info["name"], info["label"], info["effect"], info["caution"], str(info.get("w", "?")) + " × " + str(info.get("h", "?")), info["source"]]
        lines.append("| " + " | ".join(str(x).replace("|", "／").replace("\n", " ") for x in fields) + " |")
    lines += ["", "## 实际参数", "", "以下是当前版本预制件中的基准值；不把数值猜成未核实的单位。", ""]
    for item in data["pieces"]:
        info = knowledge.describe(item)
        parameters = info.get("parameters") or []
        if not parameters:
            continue
        lines += ["- **" + item["name"] + "**：" + "；".join(p["component"] + "." + p["field"] + " = " + p["value"] for p in parameters)]
    lines += ["", "附着要求由 PlacementPhase 的 Required 检查提取，含组合道具子件。`needsContact=false` 仅代表没有显式必需附着检查，仍须通过边界、重叠和其他放置规则。`w/h` 为碰撞外框，不代表每个位置都实体或危险。", "", "机器可读数据：`tournament/piece_catalog.json`；提示资料拼装：`tournament/knowledge.py`。更新游戏后应从 `/pieces` 刷新快照，再运行 `python tournament/catalogue.py` 重新生成。", ""]
    (root / "道具机制_核实图鉴.md").write_text("\n".join(lines), encoding="utf-8")
    return len(data["pieces"])


if __name__ == "__main__":
    print("已生成 %d 个条目的核实图鉴。" % generate())
