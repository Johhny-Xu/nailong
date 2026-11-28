"""Images and facts for visual checks; never infer a collision or change a game action."""
import io
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


def font(size=17):
    for path in (
        "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/msyhbd.ttc",
        "/System/Library/Fonts/PingFang.ttc",
        "/System/Library/Fonts/STHeiti Medium.ttc",
        "/System/Library/Fonts/Hiragino Sans GB.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    ):
        if Path(path).is_file():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def annotate(png, info, mp, proposal=None, preview=None, result=None, actor=""):
    """Keep original image dimensions/projection; overlays are marked as annotations."""
    if not png or not all(k in (info or {}) for k in ("left", "right", "top", "bottom")):
        return png
    image = Image.open(io.BytesIO(png)).convert("RGB")
    draw = ImageDraw.Draw(image)
    f = font()
    left, right, bottom, top = [float(info[k]) for k in ("left", "right", "bottom", "top")]
    if right <= left or top <= bottom:
        return png

    def point(x, y):
        return ((float(x)-left)/(right-left)*(image.width-1), (top-float(y))/(top-bottom)*(image.height-1))

    def label(x, y, text, color):
        box = draw.textbbox((0, 0), text, font=f)
        width, height = box[2]-box[0]+12, box[3]-box[1]+12
        x = max(2, min(image.width-width-2, x)); y = max(2, min(image.height-height-2, y))
        draw.rounded_rectangle((x, y, x+width, y+height), radius=3, fill=(20, 25, 30), outline=color, width=2)
        draw.text((x+6, y+4-box[1]), text, font=f, fill=color)

    for key, title, color in (("spawn", "出生参考点", (100, 245, 160)), ("goal", "终点参考点", (255, 205, 70))):
        ref = (mp or {}).get(key) or {}
        if "x" in ref and "y" in ref:
            x, y = point(ref["x"], ref["y"])
            draw.ellipse((x-6, y-6, x+6, y+6), outline=color, width=3)
            label(x+9, y+9, title, color)
    if proposal:
        pos = (preview or {}).get("snapped") or [proposal["x"], proposal["y"]]
        x, y = point(*pos[:2])
        color = (255, 110, 215)
        draw.ellipse((x-14, y-14, x+14, y+14), outline=color, width=3)
        draw.line((x-20, y, x+20, y), fill=color, width=2)
        draw.line((x, y-20, x, y+20), fill=color, width=2)
        label(x+18, y-43, "本次预览 · 尚未提交", color)
        for effect in (preview or {}).get("effects") or []:
            direction = effect.get("direction") or []
            if len(direction) < 2 or math.hypot(*direction[:2]) < .001:
                continue
            ox, oy = (effect.get("originOffset") or [0, 0])[:2]
            a = point(pos[0]+ox, pos[1]+oy)
            dx, dy = direction[:2]; length = math.hypot(dx, dy)
            b = (a[0]+dx/length*65, a[1]-dy/length*65)
            draw.line((*a, *b), fill=(255, 180, 50), width=4)
            ux, uy = (b[0]-a[0])/65, (b[1]-a[1])/65
            draw.polygon([b, (b[0]-ux*13-uy*6, b[1]-uy*13+ux*6), (b[0]-ux*13+uy*6, b[1]-uy*13-ux*6)], fill=(255, 180, 50))
            label(b[0]+7, b[1]+7, "作用方向（示意）", (255, 200, 90))
            break
    samples = (result or {}).get("samples") or []
    points = [point(s[1], s[2]) for s in samples if len(s) >= 3]
    if len(points) > 1:
        draw.line(points, fill=(255, 105, 105), width=4)
        x, y = points[-1]
        draw.line((x-8, y-8, x+8, y+8), fill=(255, 95, 95), width=3)
        draw.line((x-8, y+8, x+8, y-8), fill=(255, 95, 95), width=3)
        label(x+10, y+10, actor + " · 本次轨迹终点", (255, 170, 170))
    label(8, 8, "标注为辅助信息；方向箭头不表示作用范围", (225, 235, 245))
    output = io.BytesIO(); image.save(output, format="PNG")
    return output.getvalue()


def evidence(actor, event, opening=None, result=None, quotes=None, placed=None):
    """A source-tagged catalogue; image interpretation is not an engine fact."""
    result = result or {}
    facts = [{"id": "event", "source": "game_event", "text": event, "actor": actor["name"]}]
    if result.get("result"):
        facts.append({"id": "outcome", "source": "game_result", "result": result["result"], "attempt": result.get("attempt"), "cause": result.get("cause"),
                      "notice": "stuck/timeout 不等于死亡；cause 未确认道具或凶手时，不得自行指认"})
    if result.get("scores"):
        facts.append({"id": "scores", "source": "scoreboard", "scores": result["scores"]})
    if opening:
        facts.append({"id": "intention", "source": "actor_decision", "plan": opening.get("plan", ""), "piece": opening.get("piece"), "position": [opening.get("x"), opening.get("y")], "notice": "这是计划，尚未确认放置或成功"})
    for n, quote in enumerate((quotes or [])[-6:]):
        facts.append({"id": "quote%d" % (n+1), "source": "actual_chat", "name": quote.get("name"), "text": quote.get("text"), "round": quote.get("round")})
    for n, item in enumerate((placed or [])[-4:]):
        facts.append({"id": "piece%d" % (n+1), "source": "confirmed_placement", **item, "notice": "放置归属不代表造成了本次死亡"})
    return facts


REVIEW_SYSTEM = (
    "你正在玩超级鸡马。这是自己刚才决定的落点预览，真正放置尚未提交。只做一次简短视觉自查，不要重新长篇规划。"
    "粉色标记是本次道具的预检吸附位置，绿色是出生参考点，金色是终点参考点；箭头来自游戏，只表示作用方向。"
    "对照原计划，检查位置和方向是否符合你的意思，以及最近其他人放下的东西是否改变了路线。"
    "游戏的碰撞预检与作用参数比看图猜测可靠；不得因为看起来悬空就认定所有道具都非法，不得宣称路线必定可达。"
    "previewLocation 是游戏坐标计算的实际落点方位，优先于看图猜测：region 为出生段时，不得说它已在终点旁。fromGoal 为相对终点的水平、竖直距离。"
    '只回复 JSON：{"verdict":"confirm / adjust / uncertain","intentMatches":true/false/null,"reason":"简短理由"}。'
    "先独立比较计划目标与图中区域，再看 canPlace：canPlace 仅表示物理规则允许，不代表位置符合计划。"
    "明确看出不符时 intentMatches=false；即便不知道合法的新落点，也必须指出不符，不能用 confirm。看不清才用 null。"
    '确实需要改变自己的落点时，verdict=adjust，并附 replacement：{"candidateId":"当前候选编号"} 或 {"x":数字,"y":数字,"rot":0/90/180/270}。'
    "不能换手持道具。没有明确依据就用 uncertain，不要胡乱调整。"
)
