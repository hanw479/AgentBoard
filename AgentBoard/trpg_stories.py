"""Public adventure briefs and a deterministic, model-free offline demonstration."""

from functools import lru_cache
import re
from typing import NamedTuple

import trpg_lore


# The game picker and online hosts only receive these public briefs.
STORIES = [
    dict(id="train", title="雾灯列车", theme="高山悬疑",
         premise="高山夜行列车第三次经过同一座雪桥。地图上消失的白檐站台有人在挥灯。"
                 "请在天亮前找到失踪的站台，点亮返程信号灯，把候车人接下山。"),
    dict(id="tide", title="潮汐邮局", theme="海岛奇幻",
         premise="退潮只留一刻钟，礁石间却冒出一间歇业百年的邮局。岛上孩子们的声音都被封进了信里。"
                 "请赶在涨潮前找回装着声音的邮袋，送上最后一班归帆。"),
    dict(id="orbit", title="轨道春分", theme="太空救援",
         premise="环月温室的向日葵同时转向黑暗，唯一一批耐寒麦种即将冻透。"
                 "请在月影笼罩全站前查明失温原因，恢复温室供热，保住地表农场的第一季播种。"),
] + trpg_lore.STORIES


class _Role(NamedTuple):
    name: str
    job: str
    trait: str
    bond: str
    skill: str
    token: str   # Distinctive object in the personal objective.
    verbs: str   # Actions that can actually complete the objective.
    goal: str
    move: str
    payoff: str
    aliases: tuple = ()


class _Site(NamedTuple):
    place: str
    witness: str
    device: str
    clue: str
    setback: str
    followup: str


class _Adventure(NamedTuple):
    opening: str
    truth: str
    cast: tuple
    sites: tuple
    win: str
    loss: str


_TRAIN = _Adventure(
    "凌晨两点，餐车里的半杯茶向山上那头倾斜。窗外一盏煤油灯闪了两短一长，"
    "下一秒，车窗内侧结出一个小小的手印。老车长把一串铜钥匙放在桌上。“谁还记得白檐站的路？”",
    "山体滑移后，工人把站台搬进了防雪廊。旧拨道机仍把列车送回环线。"
    "两短一长是候车人的求援灯语。让返程信号灯照到廊顶的棱镜，车长就能认出岔道。",
    (
        _Role("林芒", "隧道测绘员", "看到弯路就想给它画一幅剖面图。", "师父的最后一张图只画到雪桥中央。",
              "洞察", "燕尾记号", "找|寻|辨|确认|方向|朝向|分叉|观察|比对|拓", "找到师父当年刻下的燕尾记号，确定它指的方向。",
              "我用铅笔拓下窗框的燕尾记号，观察分叉的朝向。“师父总把长边留给出路。”",
              "铅灰里现出一道长尾，指向山腹。"),
        _Role("苏禾", "夜班报务员", "说话的节奏恰好能打成电码。", "上一班报务员离开前把耳机留给了你。",
              "交涉", "平安电", "发|拍|报|传|送", "说服值班员替山脚的家属发一封平安电。",
              "我把耳机分给值班员一只，劝他先发平安电。“让山下知道我们都还在。”",
              "耳机里传来山下的回电。“等你们吃早饭。”"),
        _Role("贺川", "巡桥人", "每过一道门都先摸一摸门框。", "桥上最后一面路旗由你亲手系上。",
              "身手", "蓝路旗", "取|摘|拿|收|带回|扯下", "取回挂在车外的蓝路旗，免得后车误认。",
              "我扣好腰带，翻过护栏去摘那面蓝路旗。“别叫下一班车也拐进来。”",
              "蓝路旗落回掌心，旗角还沾着新鲜松脂。"),
        _Role("唐梨", "灯具修理师", "身上总带着一截适合应急的铜丝。", "祖母一直说灯要留给最后一个回家的人。",
              "技艺", "旧提灯", "修|点亮|点燃|复原|接通|换", "修好祖母的旧提灯，给最后一名候车人留盏灯。",
              "我试着修好旧提灯的簧片，给灯芯留一线空隙。“先备一盏能带下车的。”",
              "旧提灯亮了，提梁在桌面投下一个暖黄的圆。"),
        _Role("边野", "山地摄影师", "对景物的倒影比正面更有兴趣。", "妹妹坚持说她小时候在白檐站拍过照。",
              "洞察", "玻璃底片", "查|辨|看|找|观察|证明|冲洗|显影", "在妹妹的玻璃底片上找出白檐站存在过的证据。",
              "我对着餐灯查看玻璃底片，辨认墙上的字。“她说站名旁边有一只喜鹊。”",
              "喜鹊衔着站牌的一角，白檐两个字清清楚楚。"),
        _Role("许棠", "餐车领班", "能从一杯茶的浓淡猜出客人的心情。", "每逢下雪，你都替守道班留一壶热茶。",
              "交涉", "保温桶", "借|讨|要来|送|备|装", "请乘务长借出装热茶的保温桶，留给等车的人。",
              "我找乘务长商量借走保温桶。“车上还能烧水，站上可就难说了。”",
              "乘务长连同一摞铁杯把保温桶送到车门边。"),
    ),
    (
        _Site("行李车", "押运员", "分拣转盘", "一只托运箱的目的地被改成了雪桥内侧。", "行李架一歪，半条过道被木箱塞住。",
              "箱盖下还有一张改道通知，落款正是白檐站。"),
        _Site("尾车瞭望台", "守尾员", "风向标", "桥下有两道并行的轮印，只有一道通到桥外。", "积雪砸上玻璃，遮住了桥头。",
              "轮印旁有新撒的防滑砂，山腹那条线还在通车。"),
        _Site("餐车走廊", "茶水工", "送餐滑轨", "水壶在同一处晃了三回，列车一直在绕圈。", "茶碟滑落，清理碎片耽搁了时间。",
              "茶杯里又起了涟漪，这回离岔道只剩半圈。"),
        _Site("行车室", "副司机", "里程表", "旧图上有一条细线，绕过环线钻进了山腹。", "里程表抖了一下，读数又回到原点。",
              "旧图背面写着防雪廊的坡度，正好与眼前的斜坡相符。"),
        _Site("观景厢", "扫雪工", "除霜轮", "雾里每闪一次灯，岩壁上就亮起一粒三角形的光。", "一阵侧风卷走了最后一点灯光。",
              "三角形的光斑抖动两短一长，廊里还有人在等车。"),
        _Site("车头平台", "司灯员", "返程信号灯", "廊顶的反光恰好落在返程灯的照射范围内。", "转柄冻在原位，车轮又碾过一节接缝。",
              "灯座下面有个凹槽，恰好能卡住朝向山腹的角度。"),
    ),
    "返程信号灯转向山腹，防雪廊顶的棱镜把光折成一条银线。车长终于看清了环线旁的岔道。"
    "移进廊里的白檐站台上，最后上车的小女孩垫起脚，用掌心擦掉车窗上那枚手印。日出时，列车驶下雪线。",
    "天光盖过了那两短一长的求援灯语，车长只能在雪桥前停车。"
    "清晨，山下传来迟到的改线图，白檐站台原来搬进了防雪廊。救援班正往山上走，餐车里又沏了一壶茶。",
)

_TIDE = _Adventure(
    "一只螃蟹顶着邮帽敲响柜台。窗外，孩子们光着脚跑来，张开嘴却只吐出一串泡泡。"
    "分拣架上有六百封信，封口全在轻轻打颤。远处的归帆摇了一下铜铃。",
    "老邮局还按百年前的岛名投递。孩子们许愿时喊了新岛名，声音便被当作地址不明的信退回。"
    "在退信邮袋上并列盖上新旧岛名，让归帆带着邮袋绕岛一周，收信人就能听见自己的声音。",
    (
        _Role("贝青", "赶海向导", "用脚底就能认出沙下埋着什么。", "邮局的铜铃曾在你家门外响了七年。",
              "身手", "红铃舌", "捞|取|拿|拾|抓|带回", "从水沟里捞回铜铃掉落的红铃舌。",
              "我趁浪退跳进浅沟，伸手去捞红铃舌。“这一声可得还给它。”",
              "红铃舌一碰铃壁，滩涂上的白鹭都抬起了头。"),
        _Role("简杏", "修伞匠", "习惯把断掉的伞骨存成一束。", "你答应过船上的小邮差，下一班船开时伞一定修好。",
              "技艺", "纸伞", "修|补|换|缝|撑|接", "修复小邮差挡浪用的纸伞。",
              "我拆下一截旧伞骨，给纸伞补上断撑。“试试这回还漏不漏。”",
              "纸伞在门口撑开，漏下的海水全滚进了木桶。"),
        _Role("禾照", "旧地名抄录员", "会把海鸟的叫声写在地图边上。", "父亲留下的地契上有个谁也读不出的地名。",
              "洞察", "地契", "认|读|辨|查|看|找|观察|拓", "辨认地契上最后一个模糊的字。",
              "我用薄纸隔开地契，辨认墨痕里的最后一笔。“这个弯，像港湾。”",
              "那一笔果然属于一个湾字，纸背还压着邮戳。"),
        _Role("小满", "摆渡人", "上船前习惯给每位乘客讲一句笑话。", "你欠那只戴邮帽的螃蟹一趟船钱。",
              "交涉", "船钱", "谈|抵|还|付|偿|结|商量", "和蟹局长谈妥抵扣旧船钱的办法。",
              "我向蟹局长提议用一趟免费摆渡抵掉船钱。“来回都算我的。”",
              "蟹钳咔嗒一声，旧账上多了个圆圆的洞。"),
        _Role("方笺", "邮票画师", "常给毫不起眼的花草画肖像。", "你设计的第一枚邮票只印过一版。",
              "洞察", "浪花邮票", "辨|找|寻|看|观察|对照|查", "找出浪花邮票里藏着的第二条鱼。",
              "我借窗光观察浪花邮票的留白。“第二条鱼总往逆流的地方游。”",
              "倒过邮票，白色的鱼尾正好指着退信柜。"),
        _Role("桑渡", "风筝手", "喜欢听线轴空转的声音。", "弟弟把给海风的信挂在了最高的那根杆子上。",
              "身手", "风筝线", "解|松|救|取|收|拉", "解救缠在旗杆上的风筝线，保住弟弟的信。",
              "我攀上矮墙去解旗杆上的风筝线。“再缠一圈，信就要散了。”",
              "风筝线松开，信封在半空抖了抖翅膀。"),
    ),
    (
        _Site("收信窗", "蟹局长", "秤盘", "一封空信重得像一整段笑声。", "窗沿漫进一层海水，信纸都卷起了边。",
              "那封信的邮戳里，有张正咧着嘴大笑的脸。"),
        _Site("晾信廊", "晒盐婆婆", "晾绳滑轮", "晾绳上的每个收信地址都写着今天的岛名。", "一阵咸风把信吹成了白茫茫的一群。",
              "几张信笺上，新岛名都被打了同样的退件符号。"),
        _Site("退信柜", "螺壳管家", "抽屉暗扣", "小小的退信孔里，传来了孩子们的口哨声。", "一串气泡堵住了退信孔，连声音也听不清了。",
              "一把攥紧的小手印在邮袋上，里头还响着上课铃。"),
        _Site("印戳房", "海胆刻工", "压印机", "两枚相隔百年的岛章，底座竟能严丝合缝地拼在一起。", "印泥吃足海水，红字洇成了一片。",
              "合拢的印面恰好能盖满退信邮袋上的空白。"),
        _Site("候船廊", "摆摊阿姨", "铜铃摇柄", "旧航线图上，归帆围着小岛画了一个圈。", "浪头拍得廊板乱响，听不见船铃了。",
              "航线旁的小字说，归帆每过一户，铃就要摇一回。"),
        _Site("系船台", "白鹭船长", "吊袋绳轮", "船尾的空钩上写着四个小字，专挂退信。", "归帆向外漂了半丈，跳板悬在水面上。",
              "挂钩旁留着一个旧绳结，和退信邮袋上的一模一样。"),
    ),
    "两枚岛章在退信邮袋上拼成一枚圆月。原来邮局还认着百年前的岛名。"
    "归帆载着邮袋绕岛一周，每到一扇窗前，便有一封信自己拆开。第一个找回声音的孩子大喊了一声“到”，全岛都跟着答了到。",
    "潮水合上邮局的大门，归帆的最后一只挂钩依旧空着。沙上留下新旧两个岛名的印子，原来信件一直被退到了这里。"
    "孩子们用手势约好下次大退潮再来，一只蟹钳从浪下递出了预约单。",
)

_ORBIT = _Adventure(
    "舷窗外，月面的暗线刚刚切过太阳。种床温度每分钟下降一度，主控屏却显示一切正常。"
    "广播里，值守员压低了声音。“有人听见管壁里的那串敲击声吗？”",
    "外环维修后，温室与空置展厅的温签装反了。系统一直在给展厅供热，管壁里的声音来自温差过大的回流阀。"
    "对照实体温度找回两张温签的归属，换回它们，热流便能重新进入种床。",
    (
        _Role("石岚", "热控技师", "口袋里分门别类地放着六种垫片。", "第一次出舱时，是搭档的手套替你挡住了一片碎屑。",
              "技艺", "暖手套", "修|接|调|加热|启动|换", "修好搭档那双一直不发热的暖手套。",
              "我拆开暖手套的接头，试着接回松脱的导线。“先让指尖暖起来。”",
              "手套五指依次亮起了橙色的指示点。"),
        _Role("程苗", "种子保育员", "总把植物的成长日记写成家书。", "地表学校的学生寄来了一小袋家乡的麦子。",
              "洞察", "试种盒", "查|看|认|观察|测|辨|检验", "确认学生寄来的试种盒里还有活芽。",
              "我透过放大镜观察试种盒里的胚根。“哪怕有一粒也好。”",
              "种皮正中裂开了一条细缝，一点白芽探了出来。"),
        _Role("万巡", "舱外摄影员", "拍照之前常会先向被摄物挥一下手。", "搭档落在观察窗边的相机已经漂了两个月。",
              "身手", "漂浮相机", "取|捡|拿|够|抓|带回|捞", "在遮光板合拢前取回那台漂浮相机。",
              "我抓住吊环，荡向观察窗去够漂浮相机。“再靠近一点就行。”",
              "相机回到腕带上，取景框里还留着一片春麦。"),
        _Role("孟朔", "天地联络员", "再急的消息也会先报清地点。", "地表农场的孩子们第一次获准旁听值班频道。",
              "交涉", "旁听频道", "留|保|开|接|别关|不要关", "请调度员为孩子们保留旁听频道。",
              "我请求调度员别关旁听频道。“他们辛苦种了三个月，应该听得到结局。”",
              "值班席上，一盏写着学校名字的小灯重新亮起。"),
        _Role("黎麦", "展厅讲解员", "会把复杂的故障画成一张连环画。", "师兄在展厅落成时寄给你一张手绘的明信片。",
              "洞察", "明信片", "对照|查|看|认|辨|观察|找|读", "从明信片上辨认展厅改建前的编号。",
              "我对照明信片上的素描，查找门楣原来的编号。“这块牌子动过。”",
              "纸上清楚写着乙七，门上新牌却写着甲七。"),
        _Role("鹿闻", "维护机器人教练", "每次收工都会认真向机器道谢。", "退休的育苗机还记得你给它编的第一套动作。",
              "技艺", "育苗机", "开|启动|修|接|调|恢复|重启", "重新启动停用的育苗机，留住旧动作记录。",
              "我试着给育苗机接上备用电源，调试旧动作。“还记得怎么把土拍平吗？”",
              "小机械臂照旧轻拍三下，把最后一粒麦种盖好。"),
    ),
    (
        _Site("育种舱", "夜班园丁", "种床温度计", "种床的温度计比主控读数低了整整十二度。", "舱壁起了一层薄霜，刻度渐渐看不清了。",
              "贴近根部的测点也在降温，故障已经波及整个种床。"),
        _Site("回流井", "管线工", "回流阀", "敲击声恰好与热流转弯的间隔一致。", "阀门猛地震动，接连两次读数都作废了。",
              "每次敲击后，通往展厅的那截管壁总会升温。"),
        _Site("空展厅", "保洁员", "展台风扇", "空展柜的玻璃摸上去竟有些烫手。", "一股暖风扬起满舱细尘，视线被挡住了。",
              "展厅温度和主控屏上的温室读数分毫不差。"),
        _Site("维修栈桥", "外环领班", "滑轨锁", "检修记录上有两张同一时刻拆下的温签。", "栈桥缩回半截，通行要多绕一道弯。",
              "那天的工具清单里，温签盒只登记了一个。"),
        _Site("配热室", "轮值工程师", "配热转盘", "温室管道上那张温签的背面，依稀有展厅的印记。", "配热表一闪，刻度停在了上次读数。",
              "展厅温签的旧划痕，和温室的固定夹对得上。"),
        _Site("值班廊", "主控员", "备用面板", "两条温度曲线只要交换名字，就和现场一一吻合。", "屏幕切换到节电模式，只剩一行模糊的余温。",
              "值班廊的备份屏显示，异常始于外环检修结束的那一刻。"),
    ),
    "两张装反的温签各归原位，空展厅的热流终于回到了种床。管壁最后轻轻响了一声。"
    "月影滑出舷窗时，向日葵慢慢转回太阳的方向。地表农场收到一张照片，麦粒顶着水珠，刚刚露白。",
    "月影合拢，种床降到了保种线以下。空展厅却暖得像春天。值班员终于察觉两张温签装反了，可这季播种期已经赶不上。"
    "第一班返航船带走了剩下的种子，也带走了一份手写的复检表。",
)

_BOOKS = {"train": _TRAIN, "tide": _TIDE, "orbit": _ORBIT}


@lru_cache(maxsize=8)
def _library_adventure(story):
    """Reuse the same cast rotation, dice, mission and follow-up rules for library scenarios."""
    script = trpg_lore.private(story)
    if script is None:
        return None
    opening, demo = script["opening_example_six_seats"], script["demo"]
    roles = []
    for i, card in enumerate(trpg_lore.example_cards(story), 1):
        action = demo["cast"][i-1]
        roles.append(_Role(**card, token=action["token"],
                           verbs="|".join(map(re.escape, action["verbs"])),
                           goal=opening[f"goal_{i}"], move=action["move"], payoff=action["payoff"],
                           aliases=tuple(action.get("aliases", ()))))
    sites = []
    for site in demo["sites"]:
        if "check" in site:
            decision = script["checks"][site["check"]]["judge"]
            site = dict(site, clue=decision["success"], setback=decision["failure"])
        sites.append(_Site(*(site[k] for k in _Site._fields)))
    return _Adventure(opening["scene"], opening["truth"], tuple(roles), tuple(sites),
                      demo["win"], demo["loss"])


# Three approaches per skill. The same site can change hands across rounds.
_MOVES = {
    "洞察": (
        "我仔细检查{place}的角落。“先找人走过的痕迹。”",
        "我凑近{device}，听听有没有不该出现的声音。“再响一次就好。”",
        "我在{place}画下{device}的位置，和来时的路线对照。“哪里还空着？”",
    ),
    "交涉": (
        "我请{witness}回想异样最早出现在什么时候。“从你记得最清楚的地方说起。”",
        "我跟{witness}商量分头守住{place}的两端。“看见动静就挥手。”",
        "我把经过讲给{witness}听，请对方挑错。“有没有什么是我想当然的？”",
    ),
    "身手": (
        "我侧身穿过{place}的窄缝，去探另一头。“让我先试试脚下。”",
        "我攀上{place}的高处，探身越过挡板。“换个角度，也许能看得远点。”",
        "我赶到{place}，用引绳拉出一条通路。“顺着绳子走，别松手。”",
    ),
    "技艺": (
        "我拆开{device}的外壳，试着复位。“留心里面的小零件。”",
        "我用细绳给{device}加一道活扣。“这下可以隔远一点试了。”",
        "我给{device}做个临时支架。“只要稳住片刻就够了。”",
    ),
}
_VERBS = {
    "洞察": "洞察 观察 检查 找到 确认 辨别 辨识 查找 查看 察看 寻回 搜查 搜寻 搜索 寻找 寻访 调查 核对 辨认 追踪 推理 分析 检视 "
            "看 听 读 比对 对照 研究 勘察 探查 侦查 侦察 端详",
    "交涉": "交涉 劝说 说服 劝 请求 请教 请 提议 商量 询问 借用 借出 借来 打听 追问 盘问 问 呼喊 喊话 谈判 沟通 "
            "安抚 安慰 求助 争取 说谎 欺骗 威吓 威胁 联络 呼叫 对话 交谈 套话 协商",
    "身手": "身手 翻过 翻越 跳 跑 冲刺 冲向 攀爬 攀上 爬 躲 避开 闪避 潜入 潜行 追赶 追上 "
            "攥住 抓住 接住 抢救 拉住 扑 游向 蹲 钻过 扔 投掷 挥拳 踢 搬开 撞开 跨过 取回 摘下 摘 捞 够 解开",
    "技艺": "技艺 修理 修复 维修 检修 修好 动手 拆 组装 调试 接线 点亮 制作 安装 接通 点燃 "
            "修 启动 改装 拼接 校准 操作 修补 拧 开锁 撬开 焊 紧固 操控 绑好 调整 修缮 试修",
}
_WORDS = [(word, skill) for skill, words in _VERBS.items() for word in words.split()]
# Only entire, unambiguous low-stakes utterances may skip a roll.
_PAUSE = re.compile(r"(?:我)?(?:先|在原地|原地|暂时)?(?:等一等|等一下|等一会儿?|等等|等待|点头|点点头|挥手|打招呼|问好|自我介绍|坐下|停下|"
                    r"谢谢|你好|休息|不行动|保持沉默|跳过|待命|什么也不做)(?:一下|片刻|大家)?[。！!…]*")

_CHECKS = {
    "洞察": ("要分辨容易忽略的细节", "最不起眼的细节对上了", "关键的痕迹模糊了"),
    "交涉": ("要让对方愿意配合", "对方放下顾虑，补充了一条消息", "对方还在犹豫，时机已经错过"),
    "身手": ("要在有限的空隙里控制动作", "动作恰好赶上了空当", "落脚点比预想的更远"),
    "技艺": ("要让手头的器件配合运作", "零件重新咬合，响起一声轻响", "部件卡在了半途"),
}


def _role(book, payload, seat):
    # A rotation avoids accidental duplicates even if calls are replayed out of order.
    return book.cast[(payload["seed"] + seat - 1) % len(book.cast)]


def _goal(role, card):
    # A local player can bring a custom character without this role's backstory.
    if card and card["bond"] != role.bond:
        return f"代{role.job}完成这份委托。{role.goal}"
    return role.goal


def _site(book, p):
    # Visit each site once before circling back. Rotate assignments for larger groups.
    turn = (p["round"] - 1) * p["count"] + p["seat"] - 1
    cycle, index = divmod(turn, len(book.sites))
    # At five seats on a six-site circuit the extra rotation cancels the next step.
    if (p["count"] + 1) % len(book.sites) == 0:
        cycle = 0
    return book.sites[(p["seed"] + index + cycle) % len(book.sites)]


def _seen(p, line):
    return (any(line in e["text"] for e in p["history"] if e.get("kind") == "outcome")
            or any(line in e for e in p.get("earlier", ())))


def _follow_up(book, p):
    """Refer only to known public outcomes, never quote arbitrary event text."""
    if not p["history"]:
        return ""
    last = p["history"][-1]
    seat = last.get("seat", 0)
    who = "我"
    if seat and seat != p["seat"] and seat <= len(p["cards"]):
        who = p["cards"][seat - 1]["name"]
    text = last["text"]
    for site in book.sites:
        if site.clue in text or site.followup in text:
            if p["round"] == 1:
                return f"趁{who}在{site.place}找到突破口，"
            if p["round"] % 2:
                return f"记下{who}从{site.place}带回的消息，"
            return f"顺着{who}在{site.place}找到的线索，"
        if site.setback in text:
            return f"{who}在{site.place}受了阻，得换条路。"
    return ""


def _move(role, site, p):
    if p["round"] == 1:
        return role.move, role.skill
    if p["round"] == 2 and p.get("achieved") is False:
        return "我换个方法再试。" + role.move, role.skill
    index = p["round"] - 2
    # Start from a specialty, then try a different approach every three rounds.
    skills = list(_MOVES)
    skill = skills[(skills.index(p["card"]["skill"]) + index // 3) % len(skills)]
    template = _MOVES[skill][index % 3]
    return template.format(place=site.place, witness=site.witness, device=site.device), skill


def _interpret(text, fallback):
    if _PAUSE.fullmatch(text):
        return "免检", ""
    # Prefer the first action. Longer matches break ties, e.g. 检修 before 修.
    hits = [(text.index(word), -len(word), skill, word) for word, skill in _WORDS if word in text]
    if hits:
        _, _, skill, word = min(hits)
        return skill, f"“{word}”"
    return fallback, "按角色专长尝试"


def _pursues(role, text):
    # Keep the target and its verb in one affirmative clause. A different object
    # in the next clause must not complete a private mission by accident.
    for part in re.split(r"[。！？!?，,、；;\n]|然后|接着|转而|(?<!不)再(?!也)", text):
        target = next((name for name in (role.token, *role.aliases) if name in part), None)
        if not target:
            continue
        # "别关" is itself a goal verb. Mask positive matches before checking
        # negation so neither "别关频道" nor "替没有路帖的旅人争取空床" is lost.
        action, matches = re.subn(role.verbs, "做", part.replace(target, ""))
        if matches and not re.search(r"放弃|拒绝|无视|丢掉|先放下|不(?!顾)|别|放在?一边|"
                                     r"没(?:有)?(?:去|再|想|能|打算|把)?做", action):
            return True
    return False


def _judge(book, role, site, p):
    text = p["text"].strip()
    suggested, specialty = _move(role, site, p)
    scripted = text.endswith(suggested)
    if scripted:
        skill, intent = specialty, "这次行动"
    else:
        # Follow a specific destination named by a player, even off the default route.
        for candidate in book.sites:
            if any(key in text for key in (candidate.place, candidate.witness, candidate.device)):
                site = candidate
                break
        # For instance the name 维修栈桥 is a location, not a repair action.
        intent_text = text
        for label in (site.place, site.device, site.witness):
            intent_text = intent_text.replace(label, " ")
        skill, intent = _interpret(intent_text, p["card"]["skill"])
    if skill == "免检":
        return dict(skill=skill, difficulty="简单", reason="短暂的停顿或招呼不会改变现场局势。",
                    success="周围的动静依旧，大家还有片刻交换眼色。", failure="现场没有新的变化。",
                    achieves=False)

    # An improvised action may mention a local alias rather than a site's exact name.
    hint = p.get("narrator", {}).get("check") if not scripted else None
    if hint:
        site = next((s for s in book.sites if s.clue == hint["success"]), site)
    difficulty = "标准"
    if any(word in text for word in ("冒险", "强行", "孤注一掷", "不顾", "徒手", "纵身", "盲跳")):
        difficulty = "困难"
    elif any(word in text for word in ("借助", "事先", "预先", "协助下", "配合下", "一起", "小心翼翼")):
        difficulty = "简单"
    reason, gain, loss = _CHECKS[skill]
    purposeful = (scripted and suggested.endswith(role.move)) or _pursues(role, text)
    achieves = not p.get("achieved") and purposeful and p["goal"] == _goal(role, p["card"])
    clue = site.followup if _seen(p, site.clue) else site.clue
    success = (role.payoff if achieves else gain + "。") + clue
    return dict(skill=skill, difficulty=difficulty, reason=intent + reason + "。",
                success=success, failure=loss + "。" + site.setback, achieves=achieves)


def offline(payload):
    """Run one task in the offline demo. The table owns dice, scores and disclosure."""
    p = payload
    book = _BOOKS.get(p["story"]) or _library_adventure(p["story"])
    if book is None:
        raise ValueError("离线演示仅支持内置剧本")
    task = p["task"]
    if task == "character":
        role = _role(book, p, p["seat"])
        return dict(name=role.name, job=role.job, trait=role.trait, bond=role.bond, skill=role.skill)
    if task == "opening":
        scene = "【离线演示】" + p["premise"] + "\n" + book.opening
        goals = {f"goal_{i}": _goal(_role(book, p, i), p["cards"][i-1] if i <= len(p["cards"]) else None)
                 for i in range(1, p["count"] + 1)}
        return dict(scene=scene, truth=book.truth, **goals)
    if task == "ending":
        scene = book.win if p["won"] else book.loss
        for role in book.cast:
            if _seen(p, role.payoff):
                scene += f"后来有人问起这次冒险，大家总会先讲起{role.token}的故事。"
                break
        return dict(scene=scene)
    if task in ("act", "judge"):
        role, site = _role(book, p, p["seat"]), _site(book, p)
        if task == "act":
            move, _ = _move(role, site, p)
            return dict(text=_follow_up(book, p) + move)
        return _judge(book, role, site, p)
    raise ValueError("未知的离线演示任务")
