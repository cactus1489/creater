"""Deterministic Korean templates. No credentials, network or AI SDKs."""

import re

from app.script_writer.providers import ScriptDraft


# Entries contain five beats: hook, empathy, information, practice, CTA.
TEMPLATES = {
    "breakfast": {
        "lines": (
            "아침, 또 거르셨나요?",
            "출근 준비하다 보면 밥 챙길 틈이 없죠.",
            "전날 메뉴를 정해 두면 아침 고민이 줄어요.",
            "오늘 저녁, 내일 먹을 간단한 한 끼를 준비해 봐요.",
            "내일 아침을 위해 저장해 두세요.",
        ),
        "visuals": (
            "출근 가방 옆 비어 있는 식탁을 바라보는 장면",
            "시계를 확인하며 출근 준비하는 직장인의 손",
            "메모지에 내일 아침 메뉴 한 가지를 적는 장면",
            "주방에서 간단한 아침 한 끼를 용기에 담는 손",
            "다음 날 준비한 아침을 식탁에 놓는 장면",
        ),
        "tags": ("#아침습관", "#아침챙겨먹기"),
    },
    "movement": {
        "lines": (
            "오늘도 계속 앉아 있었나요?",
            "퇴근하고 나면 몸 움직이기도 귀찮죠.",
            "처음부터 긴 운동 시간을 잡지 않아도 괜찮아요.",
            "오늘은 편한 시간에 잠깐 일어나 가볍게 움직여 봐요.",
            "내가 할 작은 움직임을 댓글로 남겨요.",
        ),
        "visuals": (
            "업무를 마친 책상과 의자를 보여주는 장면",
            "퇴근 가방을 내려놓고 잠시 쉬는 직장인의 뒷모습",
            "일정표의 빈칸에 짧은 산책이라고 적는 손",
            "편한 신발을 신고 동네 길을 천천히 걷는 발걸음",
            "산책 후 신발을 가지런히 놓는 장면",
        ),
        "tags": ("#작은움직임", "#퇴근후산책"),
    },
    "water": {
        "lines": (
            "책상 위 컵, 비어 있나요?",
            "일에 집중하면 물 챙기는 것도 잊게 되죠.",
            "눈에 보이는 곳에 컵을 두고 떠올려 봐요.",
            "자리로 돌아올 때 내 컵을 한 번 확인해 볼까요?",
            "책상 위 작은 습관, 저장해 두세요.",
        ),
        "visuals": (
            "직장인 책상 위 비어 있는 컵을 가까이 보여주는 장면",
            "키보드 작업 중 메모를 확인하는 손",
            "책상에서 잘 보이는 곳으로 컵을 옮기는 장면",
            "자리로 돌아와 컵을 확인하고 물을 담는 손",
            "정돈된 책상 위 개인 컵을 보여주는 장면",
        ),
        "tags": ("#물마시기", "#책상위습관"),
    },
    "sleep": {
        "lines": (
            "잠들기 전, 또 늦어졌나요?",
            "퇴근 후 내 시간을 보내다 보면 밤이 깊어지죠.",
            "잠들기 전 할 일을 한 가지 줄여 보면 어때요?",
            "내일 쓸 물건을 미리 챙기고 오늘은 천천히 마무리해요.",
            "오늘 밤 해볼 습관으로 저장해 두세요.",
        ),
        "visuals": (
            "늦은 저녁 침대 옆 시계를 보여주는 장면",
            "소파 옆 탁자에 읽던 책과 휴대폰이 놓인 장면",
            "저녁 할 일 목록에서 한 가지를 지우는 손",
            "출근 가방을 미리 챙기고 조명을 낮추는 장면",
            "은은한 조명 아래 정돈된 침실을 보여주는 장면",
        ),
        "tags": ("#저녁루틴", "#수면습관"),
    },
    "general": {
        "lines": (
            "이 습관, 자꾸 미루게 되나요?",
            "바쁜 평일엔 계획한 일도 뒤로 밀리죠.",
            "처음부터 여러 개보다 한 가지로 정해 봐요.",
            "오늘 할 수 있는 가장 작은 행동을 메모하고 시작해요.",
            "나의 작은 시작을 댓글로 남겨요.",
        ),
        "visuals": (
            "미완료 표시가 있는 직장인의 메모지를 보여주는 장면",
            "출근 가방과 일정표가 놓인 책상",
            "메모지에서 오늘 할 일 한 가지에 동그라미를 치는 손",
            "작은 행동을 메모하고 완료 표시를 하는 손",
            "완료한 메모와 정돈된 책상을 보여주는 장면",
        ),
        "tags": ("#작은시작", "#하루한가지"),
    },
}


class MockScriptProvider:
    name = "template_mock"
    mode = "mock"

    def generate(self, topic: str) -> ScriptDraft:
        if any(word in topic for word in ("산책", "걷기", "운동", "움직", "스트레칭")):
            key = "movement"
        elif any(word in topic for word in ("수면", "잠", "취침", "저녁 루틴", "저녁루틴")):
            key = "sleep"
        elif re.search(r"수분|(?:^|\s)물(?:을|은|도|이|만|부터|\s|마시|먹|$)", topic):
            key = "water"
        elif any(word in topic for word in ("아침", "조식")):
            key = "breakfast"
        else:
            key = "general"
        template = TEMPLATES[key]
        lines = template["lines"]
        visuals = template["visuals"]
        if key == "general":
            lines = (*lines[:3], f"{topic}, 오늘 한 번만 해볼까요?", lines[4])
            visuals = (*visuals[:3], f"메모지에 '{topic}'을 적고 오늘 할 작은 행동을 표시하는 손", visuals[4])
        return ScriptDraft(
            template_key=key,
            title=f"직장인의 작은 습관: {topic}",
            lines=lines,
            visuals=visuals,
            caption=f"오늘의 주제: {topic}\n\n{lines[1]}\n{lines[3]}\n\n{lines[4]}",
            hashtags=("#써니의일상", "#직장인일상", "#작은습관", "#생활습관", *template["tags"]),
        )
