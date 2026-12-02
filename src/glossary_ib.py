"""Глоссарий домена «информационная безопасность» для перевода EN→RU.

Выдержан по терминологии перевода главы 1 «How to Measure Anything in
Cybersecurity Risk» (эталонный перевод в translate_work/ch1_ru_final.md).
Подключается в системный промпт LLM-переводчика.
"""

GLOSSARY_LINES: tuple[str, ...] = (
    "attack surface -> поверхность атаки",
    "breach -> утечка",
    "ransomware -> программа-вымогатель",
    "malware -> вредоносное ПО",
    "reinsurance -> перестрахование",
    "underwriting -> андеррайтинг",
    "premium -> страховая премия",
    "claim -> страховая выплата",
    "deductible -> франшиза",
    "act of war -> акт войны",
    "systemic risk -> системный риск",
    "vulnerability -> уязвимость",
    "exploit -> эксплойт",
    "hardening -> укрепление систем",
    "insider threat -> внутренняя угроза",
    "threat intelligence -> аналитика угроз",
    "risk matrix / heat map -> матрица рисков / тепловая карта",
    "likelihood -> вероятность",
    "impact -> последствия",
    "scoring -> скоринг",
    "calibrated expert -> калиброванный эксперт",
    "quantitative -> количественный",
    "Monte Carlo -> метод Монте-Карло",
    "cyber risk quantification -> количественная оценка киберриска",
    "return on control -> отдача от мер защиты",
    "CISO -> директор по ИБ",
    "IoT -> интернет вещей",
    "FDA -> ФДА",
    "GAAP -> ГААП",
    "cascade failure -> каскадный отказ",
    "attack vector -> вектор атаки",
    "supply chain -> цепочка поставок",
    "coverage -> страховое покрытие",
)

# Один компактный пример (стиль)
FEW_SHOT_EXAMPLES: tuple[tuple[str, str], ...] = (
    (
        "When insurers make bad bets, it catches up with them.",
        "Когда страховщик ошибётся в ставке — его настигнет расплата .",
    ),
)
