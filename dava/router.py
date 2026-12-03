"""Pick the model and reasoning effort for each question, so simple lookups stay cheap.

Three tiers (models set in config / .env):
    hizli    gpt-6-luna     - one fact, one date, one document lookup, greetings
    dengeli  gpt-6.1-terra  - multi-step evidence questions, summaries, lists
    derin    gpt-6.1-sol    - legal analysis, petition review, drafting, strategy

Hard rules run first (attachments and long pasted text always go deep); then
the fast model classifies the question. Any failure falls back to the deep
tier: a wrong cheap answer costs more than an expensive right one.
"""
from dataclasses import dataclass

from . import config
from .llm import json_call


@dataclass(frozen=True)
class Tier:
    name: str
    model: str
    effort: str
    label: str


TIERS = {
    "hizli": Tier("hizli", config.MODEL_FAST, "low", "Hızlı"),
    "dengeli": Tier("dengeli", config.MODEL_BALANCED, "medium", "Dengeli"),
    "derin": Tier("derin", config.MODEL_DEEP, config.EFFORT_DEEP, "Derin"),
}
ROUTER_MODEL = config.MODEL_FAST
LONG_TEXT = 1500

ROUTER_PROMPT = """Bir boşanma davası asistanına gelen soruyu sınıflandır. Asistan, WhatsApp mesajları ve dava belgeleri üzerinde arama araçları kullanarak cevap verir.

- "hizli": Tek bir olgu, tarih, tutar, mesaj veya belge aranıyor; ya da selamlaşma, teşekkür, kısa bir netleştirme. Örnek: "Kira ne kadar?", "Düğün tarihi neydi?", "B6 hangi belge?"
- "dengeli": Birden fazla aramayı birleştirme, bir konudaki mesajları listeleme/özetleme, kronoloji çıkarma. Örnek: "Ayrı yatma konusundaki mesajları listele", "Mayıs 2026 ziyaretini özetle"
- "derin": Hukuki değerlendirme, dilekçe/rapor inceleme, çelişki ve eksik tespiti, strateji, taslak yazma, lehe/aleyhe tartma, emin olamadığın her durum. Örnek: "Karşı tarafın iddialarını delillerle karşılaştır", "Nafaka talebine karşı savunma taslağı yaz"

Soru önceki cevaba dayanan kısa bir devam sorusuysa ("devam et", "2. maddeyi aç") önceki konunun zorluğunu esas al."""

ROUTER_SCHEMA = {
    "type": "object",
    "properties": {
        "tier": {"type": "string", "enum": ["hizli", "dengeli", "derin"]},
        "reason": {"type": "string"},
    },
    "required": ["tier", "reason"],
    "additionalProperties": False,
}


@dataclass
class Route:
    tier: Tier
    reason: str
    usage: object = None  # classifier usage, for tracing


async def route(client, question: str, *, has_files: bool, previous_answer: str = "", mode: str = "otomatik") -> Route:
    if mode in TIERS:
        return Route(TIERS[mode], "Kullanıcı seçimi")
    if has_files:
        return Route(TIERS["derin"], "Dosya yüklendi: belge incelemesi")
    if len(question) > LONG_TEXT:
        return Route(TIERS["derin"], "Uzun metin: inceleme gerekiyor")

    context = f"Önceki cevabın başı:\n{previous_answer[:600]}\n\n" if previous_answer else ""
    data, usage, note = await json_call(client, model=ROUTER_MODEL, instructions=ROUTER_PROMPT,
                                        text=f"{context}Soru:\n{question}", name="route", schema=ROUTER_SCHEMA)
    if not data or data.get("tier") not in TIERS:
        return Route(TIERS["derin"], f"Sınıflandırıcı sonuç vermedi, güvenli seçim ({note or 'geçersiz'})", usage)
    return Route(TIERS[data["tier"]], data["reason"], usage)
