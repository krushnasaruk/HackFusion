"""Multilingual (English, Hindi, Marathi) Telegram prompts and formatters."""

from __future__ import annotations

import html
from collections.abc import Sequence

from app.models.complaint import ComplaintRecord
from app.models.enums import ComplaintStatus, Language, UrgencyLevel

LANGUAGE_NATIVE_NAMES: dict[Language, str] = {
    Language.EN: "English",
    Language.HI: "हिन्दी (Hindi)",
    Language.MR: "मराठी (Marathi)",
}

URGENCY_LABELS: dict[Language, dict[UrgencyLevel, str]] = {
    Language.EN: {
        UrgencyLevel.LOW: "Low",
        UrgencyLevel.NORMAL: "Normal",
        UrgencyLevel.HIGH: "High",
        UrgencyLevel.URGENT: "Urgent",
    },
    Language.HI: {
        UrgencyLevel.LOW: "कम (Low)",
        UrgencyLevel.NORMAL: "सामान्य (Normal)",
        UrgencyLevel.HIGH: "उच्च (High)",
        UrgencyLevel.URGENT: "अत्यावश्यक (Urgent)",
    },
    Language.MR: {
        UrgencyLevel.LOW: "कमी (Low)",
        UrgencyLevel.NORMAL: "सामान्य (Normal)",
        UrgencyLevel.HIGH: "उच्च (High)",
        UrgencyLevel.URGENT: "तातडीचे (Urgent)",
    },
}

STATUS_LABELS: dict[Language, dict[ComplaintStatus, str]] = {
    Language.EN: {
        ComplaintStatus.AWAITING_REVIEW: "Awaiting institutional review",
        ComplaintStatus.UNDER_REVIEW: "Under review",
        ComplaintStatus.CLARIFICATION_REQUESTED: "Clarification requested",
        ComplaintStatus.RESOLUTION_PROPOSED: "Resolution proposed",
        ComplaintStatus.RESOLVED: "Resolved",
        ComplaintStatus.REOPENED: "Reopened after dispute",
        ComplaintStatus.CLOSED: "Closed",
    },
    Language.HI: {
        ComplaintStatus.AWAITING_REVIEW: "संस्थागत समीक्षा की प्रतीक्षा में",
        ComplaintStatus.UNDER_REVIEW: "समीक्षाधीन",
        ComplaintStatus.CLARIFICATION_REQUESTED: "स्पष्टीकरण अपेक्षित",
        ComplaintStatus.RESOLUTION_PROPOSED: "समाधान प्रस्तावित",
        ComplaintStatus.RESOLVED: "समाधान हो गया",
        ComplaintStatus.REOPENED: "विवाद के बाद पुनः खोला गया",
        ComplaintStatus.CLOSED: "बंद",
    },
    Language.MR: {
        ComplaintStatus.AWAITING_REVIEW: "संस्थात्मक पुनरावलोकनाच्या प्रतीक्षेत",
        ComplaintStatus.UNDER_REVIEW: "पुनरावलोकन सुरू",
        ComplaintStatus.CLARIFICATION_REQUESTED: "स्पष्टीकरण मागितले आहे",
        ComplaintStatus.RESOLUTION_PROPOSED: "निराकरण प्रस्तावित",
        ComplaintStatus.RESOLVED: "निराकरण झाले",
        ComplaintStatus.REOPENED: "आक्षेपानंतर पुन्हा उघडली",
        ComplaintStatus.CLOSED: "बंद",
    },
}


def welcome_language_prompt() -> str:
    """Initial /start greeting explaining portal purpose and asking for language."""
    return (
        "Welcome to the HackFusion Student Grievance Redressal Portal.\n"
        "You can submit a grievance here and receive a tracking ID for institutional review.\n\n"
        "हैकफ्यूजन छात्र शिकायत निवारण पोर्टल में आपका स्वागत है।\n"
        "हॅकफ्युजन विद्यार्थी तक्रार निवारण पोर्टलवर आपले स्वागत आहे.\n\n"
        "Please select your preferred language / कृपया अपनी भाषा चुनें / कृपया तुमची भाषा निवडा:"
    )


def description_prompt(language: Language) -> str:
    """Prompt student to describe their grievance in text."""
    prompts = {
        Language.EN: (
            "Language set to English.\n\n"
            "Please describe your grievance in a text message (10 to 2000 characters)."
        ),
        Language.HI: (
            "भाषा हिन्दी चुनी गई है।\n\nकृपया अपनी शिकायत का विवरण टेक्स्ट संदेश में लिखें (10 से 2000 अक्षर)।"
        ),
        Language.MR: (
            "मराठी भाषा निवडली आहे.\n\nकृपया तुमची तक्रार मजकूर संदेशात सविस्तर लिहा (10 ते 2000 अक्षरे)."
        ),
    }
    return prompts[language]


def unsupported_message_type_prompt(language: Language) -> str:
    """Inform student that only text input is supported in this step."""
    prompts = {
        Language.EN: (
            "Only text messages are supported right now. Please send your response as text."
        ),
        Language.HI: ("अभी केवल टेक्स्ट संदेश स्वीकार किए जाते हैं। कृपया अपना उत्तर टेक्स्ट में भेजें।"),
        Language.MR: ("सध्या फक्त मजकूर संदेश स्वीकारले जातात. कृपया तुमचे उत्तर मजकूर स्वरूपात पाठवा."),
    }
    return prompts[language]


def validation_feedback(
    language: Language,
    *,
    error_code: str,
    min_length: int,
    max_length: int,
) -> str:
    """Return localized guidance when description or location validation fails."""
    if error_code in {"empty_description", "description_too_short", "description_too_long"}:
        prompts = {
            Language.EN: (
                f"Please enter a valid complaint description between "
                f"{min_length} and {max_length} characters."
            ),
            Language.HI: (f"कृपया {min_length} से {max_length} अक्षरों के बीच मान्य शिकायत विवरण लिखें।"),
            Language.MR: (f"कृपया {min_length} ते {max_length} अक्षरांदरम्यान वैध तक्रार वर्णन लिहा."),
        }
        return prompts[language]

    prompts = {
        Language.EN: (
            f"Please enter a valid location between {min_length} and {max_length} characters "
            "(for example: Building A, Block B, Library, Laboratory)."
        ),
        Language.HI: (
            f"कृपया {min_length} से {max_length} अक्षरों के बीच मान्य स्थान लिखें "
            "(उदाहरण: बिल्डिंग A, ब्लॉक B, पुस्तकालय, प्रयोगशाला)।"
        ),
        Language.MR: (
            f"कृपया {min_length} ते {max_length} अक्षरांदरम्यान वैध ठिकाण लिहा "
            "(उदा.: बिल्डिंग A, ब्लॉक B, ग्रंथालय, प्रयोगशाळा)."
        ),
    }
    return prompts[language]


def category_prompt(language: Language) -> str:
    """Prompt student to select a grievance category."""
    prompts = {
        Language.EN: "Please select the grievance category from the options below:",
        Language.HI: "कृपया नीचे दिए गए विकल्पों में से अपनी शिकायत की श्रेणी चुनें:",
        Language.MR: "कृपया खालील पर्यायांमधून तुमच्या तक्रारीची श्रेणी निवडा:",
    }
    return prompts[language]


def location_prompt(language: Language) -> str:
    """Prompt student for location with concrete examples."""
    prompts = {
        Language.EN: (
            "Where did this issue occur?\nExamples: Building A, Block B, Library, Laboratory."
        ),
        Language.HI: (
            "यह समस्या कहाँ हुई है?\n"
            "उदाहरण: Building A, Block B, Library, Laboratory (पुस्तकालय / प्रयोगशाला)।"
        ),
        Language.MR: (
            "ही समस्या कोठे घडली आहे?\n"
            "उदाहरणे: Building A, Block B, Library, Laboratory (ग्रंथालय / प्रयोगशाळा)."
        ),
    }
    return prompts[language]


def urgency_prompt(language: Language) -> str:
    """Prompt student to select perceived urgency (non-binding preference)."""
    prompts = {
        Language.EN: (
            "Please select the urgency level for this grievance.\n"
            "(This records your priority indication for institutional reviewers.)"
        ),
        Language.HI: (
            "कृपया इस शिकायत के लिए तात्कालिकता (Urgency) स्तर चुनें।\n"
            "(यह संस्थागत समीक्षा के लिए आपकी प्राथमिकता दर्शाता है।)"
        ),
        Language.MR: (
            "कृपया या तक्रारीसाठी तातडीची पातळी (Urgency) निवडा.\n"
            "(हे संस्थात्मक पुनरावलोकनासाठी तुमचे प्राधान्य नोंदवते.)"
        ),
    }
    return prompts[language]


def review_card_message(
    *,
    language: Language,
    category_label: str,
    description: str,
    location: str,
    urgency: UrgencyLevel,
    original_message: str | None = None,
    ai_summary: str | None = None,
    missing_fields: Sequence[str] = (),
    requires_human_review: bool = False,
    identity_hiding_required: bool = False,
) -> str:
    """Format an HTML-safe review card before explicit confirmation."""
    safe_lang = html.escape(LANGUAGE_NATIVE_NAMES[language])
    safe_cat = html.escape(category_label)
    safe_desc = html.escape(description)
    safe_loc = html.escape(location)
    safe_urg = html.escape(URGENCY_LABELS[language][urgency])
    safe_orig = html.escape(original_message) if original_message else None
    safe_summary = html.escape(ai_summary) if ai_summary else None
    safe_missing = ", ".join(html.escape(str(item)) for item in missing_fields)

    extra_en: list[str] = []
    extra_hi: list[str] = []
    extra_mr: list[str] = []
    if safe_summary:
        extra_en.append(f"<b>AI Summary:</b> {safe_summary}")
        extra_hi.append(f"<b>एआई सारांश:</b> {safe_summary}")
        extra_mr.append(f"<b>AI सारांश:</b> {safe_summary}")
    if safe_orig and safe_orig != safe_desc:
        extra_en.append(f"<b>Original Message:</b> {safe_orig}")
        extra_hi.append(f"<b>मूल संदेश:</b> {safe_orig}")
        extra_mr.append(f"<b>मूळ संदेश:</b> {safe_orig}")
    if safe_missing:
        extra_en.append(f"<b>Missing Information:</b> {safe_missing}")
        extra_hi.append(f"<b>अनुपलब्ध जानकारी:</b> {safe_missing}")
        extra_mr.append(f"<b>गहाळ माहिती:</b> {safe_missing}")
    if requires_human_review:
        extra_en.append("<b>Review Notice:</b> Flagged for mandatory institutional human review.")
        extra_hi.append("<b>समीक्षा सूचना:</b> अनिवार्य संस्थागत मानवी समीक्षा के लिए चिह्नित।")
        extra_mr.append("<b>पुनरावलोकन सूचना:</b> अनिवार्य संस्थात्मक मानवी पुनरावलोकनासाठी चिन्हांकित.")
    if identity_hiding_required:
        extra_en.append("<b>Privacy:</b> Identity confidentiality protection will be applied.")
        extra_hi.append("<b>गोपनीयता:</b> पहचान गोपनीयता सुरक्षा लागू की जाएगी।")
        extra_mr.append("<b>गोपनीयता:</b> ओळख गोपनीयता संरक्षण लागू केले जाईल.")

    extra_block_en = ("\n" + "\n".join(extra_en)) if extra_en else ""
    extra_block_hi = ("\n" + "\n".join(extra_hi)) if extra_hi else ""
    extra_block_mr = ("\n" + "\n".join(extra_mr)) if extra_mr else ""

    templates = {
        Language.EN: (
            "<b>Please review your grievance before submission:</b>\n\n"
            f"<b>Language:</b> {safe_lang}\n"
            f"<b>Category:</b> {safe_cat}\n"
            f"<b>Location:</b> {safe_loc}\n"
            f"<b>Urgency:</b> {safe_urg}\n"
            f"<b>Description:</b> {safe_desc}"
            f"{extra_block_en}\n\n"
            "Your complaint will NOT be submitted until you tap <b>Confirm submission</b>."
        ),
        Language.HI: (
            "<b>सबमिट करने से पहले कृपया अपनी शिकायत की समीक्षा करें:</b>\n\n"
            f"<b>भाषा:</b> {safe_lang}\n"
            f"<b>श्रेणी:</b> {safe_cat}\n"
            f"<b>स्थान:</b> {safe_loc}\n"
            f"<b>तात्कालिकता:</b> {safe_urg}\n"
            f"<b>विवरण:</b> {safe_desc}"
            f"{extra_block_hi}\n\n"
            "जब तक आप <b>पुष्टि करें</b> नहीं दबाते, आपकी शिकायत दर्ज नहीं होगी।"
        ),
        Language.MR: (
            "<b>सबमिट करण्यापूर्वी कृपया तुमच्या तक्रारीची पडताळणी करा:</b>\n\n"
            f"<b>भाषा:</b> {safe_lang}\n"
            f"<b>श्रेणी:</b> {safe_cat}\n"
            f"<b>ठिकाण:</b> {safe_loc}\n"
            f"<b>तातडी:</b> {safe_urg}\n"
            f"<b>वर्णन:</b> {safe_desc}"
            f"{extra_block_mr}\n\n"
            "तुम्ही <b>सबमिशन निश्चित करा</b> दाबेपर्यंत तक्रार नोंदवली जाणार नाही."
        ),
    }
    return templates[language]


def edit_field_prompt(language: Language) -> str:
    """Ask which field the student wants to modify from confirmation."""
    prompts = {
        Language.EN: "Which field would you like to edit?",
        Language.HI: "आप किस विवरण को बदलना चाहते हैं?",
        Language.MR: "तुम्हाला कोणता तपशील बदलायचा आहे?",
    }
    return prompts[language]


def completion_message(language: Language, complaint_id: str) -> str:
    """Confirm complaint creation, show ID, and explain awaiting review."""
    safe_id = html.escape(complaint_id)
    prompts = {
        Language.EN: (
            "<b>Grievance submitted successfully.</b>\n\n"
            f"<b>Complaint ID:</b> <code>{safe_id}</code>\n"
            "<b>Status:</b> Awaiting institutional review\n\n"
            "Please save this Complaint ID. Your grievance has been recorded and is now "
            "awaiting institutional review. Use /status anytime to check your submissions."
        ),
        Language.HI: (
            "<b>आपकी शिकायत सफलतापूर्वक दर्ज हो गई है।</b>\n\n"
            f"<b>शिकायत आईडी (Complaint ID):</b> <code>{safe_id}</code>\n"
            "<b>स्थिति:</b> संस्थागत समीक्षा की प्रतीक्षा में\n\n"
            "कृपया यह शिकायत आईडी सुरक्षित रखें। आपकी शिकायत संस्थागत समीक्षा की प्रतीक्षा में है। "
            "स्थिति देखने के लिए कभी भी /status का उपयोग करें।"
        ),
        Language.MR: (
            "<b>तुमची तक्रार यशस्वीरित्या नोंदवली गेली आहे.</b>\n\n"
            f"<b>तक्रार क्रमांक (Complaint ID):</b> <code>{safe_id}</code>\n"
            "<b>स्थिती:</b> संस्थात्मक पुनरावलोकनाच्या प्रतीक्षेत\n\n"
            "कृपया हा तक्रार क्रमांक जतन करून ठेवा. तुमची तक्रार आता संस्थात्मक पुनरावलोकनाच्या "
            "प्रतीक्षेत आहे. स्थिती तपासण्यासाठी कधीही /status वापरा."
        ),
    }
    return prompts[language]


def already_completed_message(language: Language, complaint_id: str) -> str:
    """Prevent duplicate creation feedback when Confirm is tapped repeatedly."""
    safe_id = html.escape(complaint_id)
    prompts = {
        Language.EN: (
            f"This grievance was already submitted under Complaint ID <code>{safe_id}</code>. "
            "No duplicate complaint was created.\nUse /start to submit a new grievance."
        ),
        Language.HI: (
            f"यह शिकायत पहले ही आईडी <code>{safe_id}</code> के साथ दर्ज हो चुकी है। "
            "कोई डुप्लीकेट शिकायत नहीं बनाई गई।\nनई शिकायत के लिए /start भेजें।"
        ),
        Language.MR: (
            f"ही तक्रार आधीच <code>{safe_id}</code> या क्रमांकावर नोंदवली गेली आहे. "
            "दुहेरी तक्रार तयार केलेली नाही.\nनवीन तक्रारीसाठी /start पाठवा."
        ),
    }
    return prompts[language]


def cancelled_message(language: Language) -> str:
    """Confirm active draft cancellation without creating a complaint."""
    prompts = {
        Language.EN: (
            "Submission cancelled. No complaint was created and your draft was cleared.\n"
            "Send /start whenever you wish to submit a new grievance."
        ),
        Language.HI: (
            "शिकायत सबमिशन रद्द कर दिया गया है। कोई शिकायत दर्ज नहीं की गई और ड्राफ्ट हटा दिया गया।\n"
            "नई शिकायत शुरू करने के लिए /start भेजें।"
        ),
        Language.MR: (
            "तक्रार सबमिशन रद्द केले आहे. कोणतीही तक्रार नोंदवली गेली नाही व मसुदा काढून टाकला आहे.\n"
            "नवीन तक्रार सुरू करण्यासाठी /start पाठवा."
        ),
    }
    return prompts[language]


def no_active_draft_message(language: Language) -> str:
    """Inform user when /cancel is sent without an active draft."""
    prompts = {
        Language.EN: "There is no active grievance draft to cancel. Send /start to begin.",
        Language.HI: "रद्द करने के लिए कोई सक्रिय शिकायत ड्राफ्ट नहीं है। शुरू करने के लिए /start भेजें।",
        Language.MR: "रद्द करण्यासाठी कोणताही सक्रिय तक्रार मसुदा नाही. सुरू करण्यासाठी /start पाठवा.",
    }
    return prompts[language]


def help_message(language: Language) -> str:
    """Localized help text listing supported bot commands."""
    prompts = {
        Language.EN: (
            "<b>Available Commands:</b>\n"
            "/start — Start a new guided grievance submission\n"
            "/triage — Describe your issue freely with AI-assisted triage\n"
            "/status — Check status of your submitted complaints\n"
            "/language — Change preferred language (en / hi / mr)\n"
            "/cancel — Cancel the current submission draft\n"
            "/help — Show this help message"
        ),
        Language.HI: (
            "<b>उपलब्ध कमांड:</b>\n"
            "/start — नई शिकायत दर्ज करना शुरू करें\n"
            "/triage — AI-सहायित ट्राइएज के साथ अपनी समस्या लिखें\n"
            "/status — अपनी दर्ज शिकायतों की स्थिति देखें\n"
            "/language — पसंदीदा भाषा बदलें (en / hi / mr)\n"
            "/cancel — वर्तमान शिकायत ड्राफ्ट रद्द करें\n"
            "/help — सहायता संदेश देखें"
        ),
        Language.MR: (
            "<b>उपलब्ध कमांड्स:</b>\n"
            "/start — नवीन तक्रार नोंदणी सुरू करा\n"
            "/triage — AI-सहाय्यित ट्रायएजद्वारे तुमची तक्रार थेट लिहा\n"
            "/status — तुमच्या नोंदवलेल्या तक्रारींची स्थिती तपासा\n"
            "/language — पसंतीची भाषा बदला (en / hi / mr)\n"
            "/cancel — सध्याचा तक्रार मसुदा रद्द करा\n"
            "/help — ही मदत माहिती पहा"
        ),
    }
    return prompts[language]


def language_select_prompt(language: Language) -> str:
    """Localized prompt asking user to pick preferred language."""
    prompts = {
        Language.EN: "Please select your preferred language:",
        Language.HI: "कृपया अपनी पसंदीदा भाषा चुनें:",
        Language.MR: "कृपया तुमची पसंतीची भाषा निवडा:",
    }
    return prompts[language]


def language_updated_message(language: Language) -> str:
    """Confirm language preference change cleanly."""
    prompts = {
        Language.EN: "Preferred language updated to English.",
        Language.HI: "पसंदीदा भाषा हिन्दी में अपडेट की गई है।",
        Language.MR: "पसंतीची भाषा मराठीत अपडेट केली आहे.",
    }
    return prompts[language]


def triage_welcome_prompt(language: Language) -> str:
    """Prompt citizen to describe their grievance directly for AI-assisted triage."""
    prompts = {
        Language.EN: (
            "<b>AI-Assisted Grievance Intake</b>\n\n"
            "Please describe your grievance in one text message (English, Hindi, or Marathi).\n"
            "I will extract key details, suggest a category, check institutional policy, "
            "and let you review everything before submission."
        ),
        Language.HI: (
            "<b>AI-सहायित शिकायत पंजीकरण</b>\n\n"
            "कृपया अपनी शिकायत एक टेक्स्ट संदेश में लिखें (अंग्रेज़ी, हिन्दी या मराठी में)।\n"
            "मैं मुख्य विवरण निकालूँगा, श्रेणी सुझाऊँगा और सबमिट करने से पहले आपको समीक्षा कार्ड दिखाऊँगा।"
        ),
        Language.MR: (
            "<b>AI-सहाय्यित तक्रार नोंदणी</b>\n\n"
            "कृपया तुमची तक्रार एका मजकूर संदेशात लिहा (इंग्रजी, हिंदी किंवा मराठीत).\n"
            "मी मुख्य तपशील काढेन, वर्गवारी सुचवेन आणि सबमिट करण्यापूर्वी तुम्हाला पडताळणी कार्ड दाखवेन."
        ),
    }
    return prompts[language]


def ai_clarification_prompt(language: Language, question: str) -> str:
    """Format a single safe localized clarification question."""
    safe_q = html.escape(question)
    headers = {
        Language.EN: "To complete your grievance details, please answer one question:",
        Language.HI: "आपकी शिकायत का विवरण पूरा करने के लिए कृपया एक प्रश्न का उत्तर दें:",
        Language.MR: "तुमच्या तक्रारीचा तपशील पूर्ण करण्यासाठी कृपया एका प्रश्नाचे उत्तर द्या:",
    }
    return f"{headers[language]}\n\n{safe_q}"


def ai_fallback_manual_notice(language: Language) -> str:
    """Explain safe manual continuation when AI triage is unavailable or bypassed."""
    prompts = {
        Language.EN: (
            "AI assistance is unavailable right now, so we have kept your grievance text safely "
            "and switched to guided manual selection."
        ),
        Language.HI: (
            "AI सहायता अभी उपलब्ध नहीं है, इसलिए आपका शिकायत विवरण सुरक्षित रखकर "
            "मैन्युअल चयन पर आगे बढ़ रहे हैं।"
        ),
        Language.MR: (
            "AI मदत सध्या उपलब्ध नाही, त्यामुळे तुमचा तक्रार मजकूर सुरक्षित ठेवून "
            "मार्गदर्शित मॅन्युअल निवडीकडे वळवले आहे."
        ),
    }
    return prompts[language]


def idle_prompt(language: Language) -> str:
    """Prompt user in IDLE/COMPLETED/CANCELLED state to use /start."""
    prompts = {
        Language.EN: "Send /start to begin a new grievance submission, or /help for commands.",
        Language.HI: "नई शिकायत शुरू करने के लिए /start भेजें, या कमांड देखने के लिए /help भेजें।",
        Language.MR: "नवीन तक्रार सुरू करण्यासाठी /start पाठवा, किंवा कमांड्ससाठी /help पाठवा.",
    }
    return prompts[language]


def expired_session_prompt(language: Language) -> str:
    """Inform user that an inactive draft expired and was cleared."""
    prompts = {
        Language.EN: (
            "Your previous grievance draft expired due to inactivity and was cleared.\n"
            "Please send /start to begin a new submission."
        ),
        Language.HI: (
            "निष्क्रियता के कारण आपका पिछला शिकायत ड्राफ्ट समाप्त हो गया और हटा दिया गया।\n"
            "नई शिकायत शुरू करने के लिए कृपया /start भेजें।"
        ),
        Language.MR: (
            "निष्क्रियतेमुळे तुमचा मागील तक्रार मसुदा कालबाह्य झाला आणि पुसला गेला.\n"
            "नवीन तक्रार सुरू करण्यासाठी कृपया /start पाठवा."
        ),
    }
    return prompts[language]


def invalid_step_input_prompt(language: Language) -> str:
    """Safely handle unexpected callbacks or out-of-order inputs."""
    prompts = {
        Language.EN: (
            "That option is not valid for the current step. Please use the active prompt "
            "or send /cancel to restart."
        ),
        Language.HI: (
            "यह विकल्प वर्तमान चरण के लिए मान्य नहीं है। कृपया सक्रिय निर्देश का पालन करें "
            "या पुनः शुरू करने के लिए /cancel भेजें।"
        ),
        Language.MR: (
            "हा पर्याय सध्याच्या टप्प्यासाठी वैध नाही. कृपया सक्रिय सूचनेचे पालन करा "
            "किंवा पुन्हा सुरू करण्यासाठी /cancel पाठवा."
        ),
    }
    return prompts[language]


def status_empty_message(language: Language) -> str:
    """Respond when the requesting Telegram identity has no submitted complaints."""
    prompts = {
        Language.EN: (
            "You have not submitted any complaints from this Telegram account yet.\n"
            "Send /start to submit one."
        ),
        Language.HI: (
            "इस टेलीग्राम खाते से अभी तक कोई शिकायत दर्ज नहीं की गई है।\n"
            "नई शिकायत दर्ज करने के लिए /start भेजें।"
        ),
        Language.MR: (
            "या टेलिग्राम खात्यावरून अद्याप कोणतीही तक्रार नोंदवलेली नाही.\n"
            "नवीन तक्रार नोंदवण्यासाठी /start पाठवा."
        ),
    }
    return prompts[language]


def status_denied_or_not_found_message(language: Language) -> str:
    """Return safe non-enumerable message for missing or unauthorized complaint lookup."""
    prompts = {
        Language.EN: "Complaint not found or you do not have permission to view it.",
        Language.HI: "शिकायत नहीं मिली या आपको इसे देखने की अनुमति नहीं है।",
        Language.MR: "तक्रार सापडली नाही किंवा तुम्हाला ती पाहण्याची परवानगी नाही.",
    }
    return prompts[language]


def invalid_complaint_id_message(language: Language) -> str:
    """Explain expected complaint ID format when /status <id> has bad syntax."""
    prompts = {
        Language.EN: "Invalid Complaint ID format. Expected format: HF-YYYY-XXXXXXXX.",
        Language.HI: "अमान्य शिकायत आईडी प्रारूप। अपेक्षित प्रारूप: HF-YYYY-XXXXXXXX।",
        Language.MR: "अवैध तक्रार क्रमांक स्वरूप. अपेक्षित स्वरूप: HF-YYYY-XXXXXXXX.",
    }
    return prompts[language]


def format_status_list(language: Language, complaints: Sequence[ComplaintRecord]) -> str:
    """Render scoped complaint status summary lines without leaking internal data."""
    headers = {
        Language.EN: "<b>Your submitted complaints:</b>",
        Language.HI: "<b>आपकी दर्ज की गई शिकायतें:</b>",
        Language.MR: "<b>तुमच्या नोंदवलेल्या तक्रारी:</b>",
    }
    lines = [headers[language], ""]
    for record in complaints[:10]:
        status_text = html.escape(STATUS_LABELS[language][record.status])
        urg_text = html.escape(URGENCY_LABELS[language][record.urgency])
        cat_text = html.escape(record.category_label)
        created_str = record.created_at.strftime("%Y-%m-%d %H:%M UTC")
        lines.append(
            f"• <code>{html.escape(record.complaint_id)}</code> — "
            f"{cat_text} | {urg_text} | {status_text} ({created_str})"
        )
    return "\n".join(lines)


def format_single_status(language: Language, record: ComplaintRecord) -> str:
    """Render single scoped complaint status safely."""
    status_text = html.escape(STATUS_LABELS[language][record.status])
    urg_text = html.escape(URGENCY_LABELS[language][record.urgency])
    cat_text = html.escape(record.category_label)
    created_str = record.created_at.strftime("%Y-%m-%d %H:%M UTC")
    return (
        f"<b>Complaint ID:</b> <code>{html.escape(record.complaint_id)}</code>\n"
        f"<b>Category:</b> {cat_text}\n"
        f"<b>Urgency:</b> {urg_text}\n"
        f"<b>Status:</b> {status_text}\n"
        f"<b>Submitted:</b> {created_str}"
    )


def safe_internal_error_message(language: Language) -> str:
    """Generic safe fallback when an unexpected backend error occurs."""
    prompts = {
        Language.EN: (
            "An unexpected error occurred while processing your request. Please try again."
        ),
        Language.HI: "आपके अनुरोध को संसाधित करते समय एक त्रुटि हुई। कृपया पुनः प्रयास करें।",
        Language.MR: "तुमची विनंती प्रक्रिया करताना अनपेक्षित त्रुटी आली. कृपया पुन्हा प्रयत्न करा.",
    }
    return prompts[language]
