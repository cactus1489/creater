"""Deterministic scene analysis for a future image adapter; no API calls."""

from app.planner.reel_plan import validate_plan


COMMON_STYLE = ("자연스럽고 친근한 한국 직장인 일상, 과장 없는 생활 브이로그, "
                "차분한 베이지·네이비 색감, 부드러운 자연광, 같은 의상과 공간의 일관성 유지")
CHARACTER = "동일한 가상의 성인 직장인, 베이지 상의와 네이비 하의, 실제 얼굴 참조 없이 손이나 뒷모습 중심"
NEGATIVE = "이미지 안 글자·자막·로고·워터마크 금지. 실제 인물 얼굴 복제, 감량 효과 비교, 의료 효능 표현 금지."


def build_prompts(plan: dict) -> dict:
    validate_plan(plan)
    scenes = []
    for scene in plan["scenes"]:
        visual = scene["video_description"]
        content = visual + " " + scene["subtitle"]
        if any(word in content for word in ("산책", "걷", "신발", "길")):
            location, time = "집 근처 동네 산책길", "퇴근 후 이른 저녁"
        elif any(word in content for word in ("침실", "잠", "침대", "조명")):
            location, time = "아늑하고 정돈된 집", "저녁"
        elif any(word in content for word in ("식탁", "주방", "메뉴", "아침", "한 끼")):
            location = "소박하고 정돈된 집 주방과 식탁"
            time = "저녁 준비 시간" if any(word in content for word in ("전날", "저녁", "내일")) else "출근 전 아침"
        else:
            location, time = "정돈된 직장인 책상과 생활 공간", "평일 낮"
        fields = {
            "scene_id": scene["id"], "message": scene["subtitle"], "character": CHARACTER,
            "action": visual, "location": location, "time_of_day": time,
            "camera": "세로 9:16, 피사체 중앙, 손과 생활 소품 위주의 미디엄/클로즈업, 하단 자막 여백",
            "lighting": "부드럽고 자연스러운 확산광", "mood": "편안하고 친근한 현실적 일상",
        }
        fields["prompt"] = (f"공통 스타일: {COMMON_STYLE}. 핵심 메시지(화면에 글자로 쓰지 않음): {fields['message']}. "
                            + ". ".join(f"{key}: {fields[key]}" for key in
                                        ("character", "action", "location", "time_of_day", "camera", "lighting", "mood"))
                            + ". " + NEGATIVE)
        fields["negative_prompt"] = NEGATIVE
        scenes.append(fields)
    return {"analysis_mode": "template", "common_style": COMMON_STYLE, "scenes": scenes}
