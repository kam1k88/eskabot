"""Глоссарий домена «информационная безопасность» для перевода EN→RU.

Выдержан по терминологии перевода главы 1 «How to Measure Anything in
Cybersecurity Risk» (эталонный перевод в translate_work/ch1_ru_final.md).
Подключается в системный промпт LLM-переводчика.
"""

GLOSSARY_LINES: tuple[str, ...] = (
    "attack surface -> поверхность атаки",
    "data breach / breach -> утечка (данных)",
    "ransomware -> программа-вымогатель",
    "malicious code / malware -> вредоносный код / вредоносное ПО",
    "reinsurance -> перестрахование",
    "underwriting -> андеррайтинг",
    "premium -> страховая премия",
    "claim -> страховая выплата (по страховому случаю)",
    "retention -> удержание (в розничном страховании — франшиза)",
    "deductible -> франшиза",
    "act of war -> акт войны",
    "systemic risk -> системный риск",
    "vulnerability -> уязвимость",
    "exploit -> эксплойт",
    "hardening -> укрепление (систем)",
    "insider threat -> внутренняя угроза",
    "hacktivist -> хактивист",
    "threat intelligence -> аналитика угроз",
    "vulnerability management -> управление уязвимостями",
    "risk matrix / heat map -> матрица рисков / тепловая карта",
    "likelihood -> вероятность",
    "impact -> последствия",
    "scoring -> балльная оценка (скоринг)",
    "calibrated expert -> калиброванный эксперт",
    "quantitative methods -> количественные методы",
    "Monte Carlo -> метод Монте-Карло",
    "decomposition -> декомпозиция",
    "cyber risk quantification -> количественная оценка киберриска (CRQ)",
    "return on control -> отдача от мер защиты",
    "analysis placebo -> аналитическое плацебо",
    "chief information security officer -> директор по информационной безопасности (CISO)",
    "chief risk officer -> директор по рискам (CRO)",
    "Internet of Things -> интернет вещей",
    "cascade failure -> каскадный отказ",
    "attack vector -> вектор атаки",
    "patch -> патч",
    "supply chain -> цепочка поставок",
    "policy (insurance) -> страховой полис",
    "coverage -> страховое покрытие",
)

# Few-shot пример из эталонного перевода (стиль + терминология)
FEW_SHOT_EXAMPLES: tuple[tuple[str, str], ...] = (
    (
        "Everything's fine today, that is our illusion. — Voltaire, 1759",
        "«Сегодня у нас всё хорошо» — вот наша иллюзия. — Вольтер, 1759",
    ),
    (
        "When insurers make bad bets, it catches up with them. "
        "However, to be competitive they can't just charge whatever they want.",
        "Ошибётся страховщик в ставке — расплата его настигнет. "
        "При этом, чтобы оставаться конкурентоспособным, он не может назначать "
        "любые премии, какие вздумается.",
    ),
    (
        "Richard would point out that insurance companies reveal their concern "
        "about a risk when they increase their premiums or tighten their "
        "underwriting requirements.",
        "Ричард любит подчёркивать: страховые компании выдают свою тревогу о "
        "риске, когда поднимают премии или ужесточают требования андеррайтинга.",
    ),
)
