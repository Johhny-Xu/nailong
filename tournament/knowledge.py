"""Compact, source-backed facts for the offered pieces and visible obstacles.

Mechanics describe code; dimensions, placement checks and numeric parameters
come from the installed game's prefab metadata. Unknown facts stay unknown.
"""
import re

CATALOG = {}

# component: Chinese name, effect, practical limitation, source
MECHANICS = {
    "Spring": ("弹簧", "从触发面接触时沿弹簧方向施加冲量，并恢复空中跳跃机会", "旋转会改变弹射方向；它不是任意方向接触都弹", "Spring.cs"),
    "AutoDoor": ("机关门", "按 timed 配置定时开关或检测角色开关，关闭时恢复门碰撞", "不要假设常开；单向门的检测与朝向有关", "AutoDoor.cs"),
    "FireHydrant": ("消防栓", "周期性升起水柱和顶盖，改变上方的碰撞与落脚位置", "水柱高度与顶盖位置会变化；不能按静态柱子规划", "FireHydrant.cs"),
    "PunchingPlant": ("拳击植物", "检测角色并出拳，按 PunchStrength 施加击退", "击退方向与角色相对位置有关，可能把角色推入坑或危险区", "PunchingPlant.cs"),
    "ProjectileLauncher": ("发射器", "按自身朝向和发射间隔发射指定弹体", "旋转改变射线方向；具体弹体的碰撞效果不能仅由名称类推", "ProjectileLauncher.cs"),
    "RotateBlock": ("旋转机关", "围绕旋转中心按角速度、间隔和方向旋转，可携带附着物", "危险性取决于附着物与 killType；旋转轮胎不是弹簧", "RotateBlock.cs"),
    "CollapsingBlock": ("活板门", "从上方踩到后经过 Delay 打开并关闭支撑碰撞，复位后重新关闭", "不能久站；门打开后下方若是坑就会坠落", "CollapsingBlock.cs"),
    "MovingPlatform": ("悬浮移动平台", "沿 moveAngle 方向按 moveSpeed 移动，到 maxDistance 后反向", "需预测到达落点时平台的位置；不是静止的空中砖块", "MovingPlatform.cs"),
    "HorizontalMovingPlatform": ("往返平台", "按配置角度、速度和距离往返运动，并给接触角色传递平台运动", "斜向和长距离变体使用同类运动逻辑，以当前预制件参数为准", "HorizontalMovingPlatform.cs"),
    "FlippingBlock": ("翻转尖刺", "按 Interval 周期翻转机关，危险面随状态切换", "不要将当前安全面当作永久安全面", "FlippingBlock.cs"),
    "LinearSaw": ("往复锯", "锯片沿导轨移动并形成危险区", "按运动范围避让，碰撞边界不等于整件道具外框", "LinearSaw.cs"),
    "Teleporter": ("传送门", "只有已连接 Destination 且双方可用时才传送角色；有传送时间和冷却", "单独放一个未连接的门不能传送；出口被挡也会影响使用", "Teleporter.cs"),
    "Spraypaint": ("喷漆", "放置后给范围内允许自定义颜色的道具染色", "覆盖了 Bomb.onExplode，不执行普通炸弹的拆除逻辑，不应拿来清路", "Spraypaint.cs"),
    "Bomb": ("拆除炸弹", "放置引爆后损坏或拆除爆炸范围内可交互、非不可摧毁的道具", "用于建造阶段清障；不能把场景里不可摧毁的地形炸掉", "Bomb.cs"),
    "Blackhole": ("黑洞", "对附近物体产生吸引，角色进入死亡范围后被吞噬", "可影响路线与运动物体；不要把吸引范围与死亡范围混为一谈", "Blackhole.cs"),
    "Coin": ("金币", "角色拾取并携带金币，原版有到达终点后的金币奖励逻辑", "本赛场只按到旗排名计分，金币不另加赛场积分", "Coin.cs"),
    "FerrisWheel": ("摩天轮", "旋转轮带动多个平台绕中心运动", "需预测平台相位，不是整块静态可行走区域", "FerrisWheel.cs"),
    "HoneyPiece": ("蜂蜜", "给接触角色施加黏滞类物理效果，影响移动或起跳", "具体粘性取预制件参数；不能照常规冲刺节奏通过", "HoneyPiece.cs"),
    "Honey": ("蜂蜜", "给接触角色施加移动与跳跃黏滞效果", "Stickiness 与 JumpStickiness 分别影响不同动作", "Honey.cs"),
    "HockeyShooter": ("冰球发射器", "发射冰球并能向命中的角色施加冲量", "不把它简单等同于弩箭；击退可能把角色送进危险区", "HockeyShooter.cs"),
    "Ice": ("冰面", "接触时降低摩擦，使角色打滑", "提前减速并给落点留出制动距离", "Ice.cs"),
    "Treadmill": ("传送带", "给站在带面上的角色施加沿带面方向的运动", "反向传送带会抵消前进；旋转会改变作用方向", "Treadmill.cs"),
    "UpBlower": ("鼓风机", "风区沿设备朝向推动角色，也可推动支持的弹体", "风力受区域和方向影响，不能把整个外框当作同样强的推力区", "BlowerPusher.cs"),
    "SwingingAxe": ("摆斧", "斧头往复摆动，运动刃部形成危险碰撞", "按时机通过，支架与斧刃的作用不同", "SwingingAxe.cs"),
    "PressureTriggerSpikes": ("感压尖刺", "角色进入触发区后伸出尖刺，带有复位锁定时间", "踩中触发区后不要停留或立即折返", "PressureTriggerSpikes.cs"),
    "PunchingBlock": ("拳击方块", "触发后伸出拳头，拳头运动和危险区由动画控制", "留意伸出方向，不能把外壳全当安全平台", "PunchingBlock.cs"),
    "CrumblingBlock": ("易碎平台", "接触或满足冲击条件后进入碎裂、下落并关闭碰撞的过程", "各变体尺寸与延迟以当前预制件为准，落脚后尽快离开", "CrumblingBlock.cs"),
    "Stopwatch": ("秒表", "拾取后通过 Timekeeper 添加全局慢动作源", "Arena 同时控制 timeScale，实际减速效果须实机核实，不能假定只影响对手", "Stopwatch.cs"),
    "Jetpack": ("喷射背包", "拾取后角色可在空中按住 jump 使用背包推力", "推力和燃料受游戏设置约束，不能假定无限飞行", "Jetpack.cs / Character.cs"),
    "JetpackDispenser": ("背包发放器", "按冷却发放喷射背包，可配置每轮数量或无限供给", "不是始终无限；看 InfiniteJetpacks 和 JetpacksPerRound", "JetpackDispenser.cs"),
    "Beehive": ("蜂巢", "被触发后释放蜂群追踪角色，危险来自移动的蜂群", "绕开蜂群路径，不要只避让蜂巢外框", "Beehive.cs / BeeSwarm.cs"),
    "AnimalCannon": ("人体大炮", "把进入炮口的角色装入后沿炮口方向发射，也能与弹体互动", "这是运送角色的大炮，不是周期发射炮弹的普通射击塔", "AnimalCannon.cs"),
    "Lighter": ("喷火器", "按间隔交替开关火焰危险区", "有开关节奏，不是永久喷火；旋转会改变危险方向", "Lighter.cs"),
    "Thwomp": ("下压重锤", "检测到触发目标后下落，落地或到最大距离后等待再返回", "危险来自落锤路径；不是单纯按固定间隔坠落", "Thwomp.cs / AnvilDropper.cs"),
    "DancingMovingMultipiecePlatform": ("感应移动平台", "角色触发后驱动平台沿设定路径移动并返回", "不等同于无条件周期摆动，要考虑触发和返回延迟", "DancingMoverCharacterTrigger.cs / DancingMoverRecordPlayer.cs"),
    "GoalBlock": ("终点", "角色到达有效终点区域后完成跑图", "到旗次数少、用时短者排名靠前", "GoalBlock.cs"),
}

NAMES = {"Hay Bale": "干草垛", "Barrel": "木桶", "L-Girder": "L 形梁", "Stairs": "楼梯", "Scaffold": "脚手架", "Spikey Ball": "刺球", "Start Plank": "出生平台", "Goal Block": "终点块", "Crossbow": "十字弩", "Ball Launcher": "球发射器", "PaperAirplaneShooter": "纸飞机发射器", "Spinning Death": "旋转锯", "Spinning Tire": "旋转轮胎", "Automatic Door": "自动门", "One Way Door": "单向门", "SetPiece_InvisibleWall": "隐形墙", "SetPiece_DeathPit": "死亡区"}
NAMES.update({"Block": "单格木块", "Double Block": "两格木板", "Triple Block": "三格木板", "4-Block": "四格木板", "5-Block": "五格木板", "6-Block": "六格木板",
              "CrumbleBlockA": "单格易碎块", "CrumbleBlockB": "两格易碎板", "CrumbleBlockC": "三格易碎板", "CrumbleBlockD": "竖向易碎板"})


def install(items):
    global CATALOG
    CATALOG = {item["name"]: item for item in items if item.get("name")}


def describe(item):
    name = item.get("sourceName") or item.get("name") or "未知道具"
    base = CATALOG.get(name) or {}
    metadata = item.get("metadata") or base.get("metadata") or {}
    components = set(metadata.get("components") or [])
    profiles = [MECHANICS[c] for c in MECHANICS if c in components]
    if profiles:
        profile = profiles[0]
        result = {"name": name, "label": NAMES.get(name, profile[0]), "effect": profile[1], "caution": profile[2], "source": " / ".join(dict.fromkeys(p[3] for p in profiles))}
    elif name in ("SetPiece_InvisibleWall", "SetPiece_DeathPit"):
        result = {"name": name, "label": NAMES[name], "effect": "不可见的阻挡碰撞" if "InvisibleWall" in name else "关卡死亡区域", "caution": "按地图中的实际边界避让", "source": "游戏关卡预制件"}
    elif metadata.get("category") in ("PLATFORM", "ATTACHMENT") or re.fullmatch(r"(?:Double |Triple )?Block|[4-6]-Block|SetPiece\d+", name):
        hazard = metadata.get("category") == "ATTACHMENT" or name.startswith("Barbed Wire") or name == "Spikey Ball"
        result = {"name": name, "label": NAMES.get(name, "带刺铁丝" if name.startswith("Barbed Wire") else "静态平台"), "effect": "带刺的接触危险物" if hazard else "静态碰撞平台，可搭路、垫脚或挡路", "caution": "避免接触危险面" if hazard else "按完整外形留出空间；没有弹跳、滚动或移动组件，不应臆测额外效果", "source": "游戏预制件组件 / Placeable.cs"}
    else:
        result = {"name": name, "label": NAMES.get(name, name), "effect": "尚未核实此道具的专用机制", "caution": "仅使用尺寸、碰撞和实测结果，不能由英文名称猜测作用", "source": "待核实"}
    if name.startswith("Barbed Wire") or name == "Spikey Ball":
        result.update(label=NAMES.get(name, "带刺铁丝"), effect="接触危险面会伤害角色的带刺障碍", caution="外框中安全部分和危险面不同，避免直接碰触刺面", source="游戏预制件危险碰撞配置 / Placeable.cs")
    for key in ("w", "h", "rot"):
        if item.get(key, base.get(key)) is not None:
            result[key] = item.get(key, base.get(key))
    if metadata:
        result["placement"] = metadata.get("placement") or {}
        result["parameters"] = metadata.get("parameters") or []
        result["category"] = metadata.get("category")
        result["killType"] = metadata.get("killType")
        result["directions"] = metadata.get("directions") or []
    if "effects" in item:
        result["effects"] = item["effects"]
    return result


def offered(items):
    return [{"slot": item.get("slot"), "netId": item.get("netId"), **describe(item)} for item in items]


def obstacles(items):
    """Describe each present kind once; coordinates remain in map.pieces."""
    names = set()
    result = []
    for item in items:
        if item.get("name") in names:
            continue
        names.add(item.get("name"))
        result.append(describe(item))
    return result
