"""Real-person reference prompt policy, separate from unchanged Mock prompts."""

from app.image_generator.base import SceneChanges


ROLE_LABELS = {"front": "정면 얼굴", "left_45": "왼쪽 45도", "right_45": "오른쪽 45도",
               "upper_body": "상반신", "full_body": "전신", "profile_left": "왼쪽 측면",
               "profile_right": "오른쪽 측면", "expression": "표정", "other": "기타"}
NEGATIVE = "이미지 안 글자·자막·로고 금지. 다른 인물로 변경, 무단 외모 변경, 과도한 미화, 체형 왜곡, 감량 효과 비교 금지."


def build_reference_prompt(scene: dict, references: tuple, preserve_features: tuple[str, ...],
                           changes: SceneChanges, allow_hair_change: bool,
                           model: str, resolution: str, width: int, height: int) -> tuple[str, str]:
    roles = "; ".join(f"{i + 1}. {ref.image_id}={ref.role}({ROLE_LABELS[ref.role]})" for i, ref in enumerate(references))
    values = {"의상": changes.clothing, "배경": changes.background, "장소": changes.location,
              "포즈": changes.pose, "행동": changes.action, "헤어스타일": changes.hairstyle}
    instructions = "\n".join(f"{name}: {value if value is not None else '참조 사진 유지'}" for name, value in values.items())
    prompt = (
        "사용자가 확인한 참조 사진 속 동일한 실제 성인의 얼굴 정체성을 유지한다.\n"
        "얼굴형, 눈, 눈썹, 코, 입, 피부색과 외모의 일관성, 신체 비율을 유지한다. "
        "지정하지 않은 외모 특징은 임의로 변경하지 않는다. 얼굴을 새로 추정하거나 다른 인물로 바꾸지 않는다.\n"
        f"유지할 특징: {', '.join(preserve_features)}.\n"
        f"헤어스타일 변경 허용 여부: {'허용하되 명시한 변경만 적용' if allow_hair_change else '불허, 참조 사진 유지'}.\n"
        f"참조 사진 순서와 역할: {roles}. 얼굴 참조와 상반신·전신 참조는 같은 인물의 상호 보완 자료다.\n"
        f"장면 핵심 메시지(이미지 안에 글자로 표시하지 않음): {scene['subtitle']}\n"
        f"명시적 장면 변경 사항(미지정 항목 유지):\n{instructions}\n"
        "자연스럽고 친근한 직장인 일상, 부드러운 자연광, 과장 없는 생활 브이로그. "
        "세로 9:16, 하단 자막 여백.\n"
        f"모델: {model}. 출력 해상도: {resolution}, {width}x{height}."
    )
    return prompt, NEGATIVE
