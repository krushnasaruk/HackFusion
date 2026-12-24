"""Hindi and Marathi labels for the official district grievance categories."""

from __future__ import annotations

from app.models.enums import Language

# Keyed by the English label built from the category master ("Category: Subcategory").
# A row that is not listed here is shown in English.
_LABELS: dict[str, tuple[str, str]] = {
    "Roads and Infrastructure: Potholes / damaged roads": (
        "सड़क: गड्ढे / खराब सड़क",
        "रस्ते: खड्डे / खराब रस्ता",
    ),
    "Roads and Infrastructure: Footpath / sidewalk damage": (
        "सड़क: टूटा फुटपाथ",
        "रस्ते: खराब पदपथ",
    ),
    "Water Supply: Pipeline leakage": (
        "जल आपूर्ति: पाइपलाइन रिसाव",
        "पाणीपुरवठा: पाइपलाइन गळती",
    ),
    "Water Supply: Irregular water supply": (
        "जल आपूर्ति: अनियमित पानी",
        "पाणीपुरवठा: अनियमित पाणी",
    ),
    "Water Supply: Water quality concern": (
        "जल आपूर्ति: पानी की गुणवत्ता",
        "पाणीपुरवठा: पाण्याची गुणवत्ता",
    ),
    "Sanitation and Waste: Missed waste collection": (
        "सफाई: कचरा नहीं उठाया गया",
        "स्वच्छता: कचरा उचलला नाही",
    ),
    "Sanitation and Waste: Open dumping / litter": (
        "सफाई: खुले में कचरा",
        "स्वच्छता: उघड्यावर कचरा",
    ),
    "Drainage and Flooding: Blocked drainage": (
        "जल निकासी: बंद नाली",
        "सांडपाणी: तुंबलेली गटार",
    ),
    "Street Lighting and Electricity: Streetlight not working": (
        "बिजली: स्ट्रीट लाइट बंद",
        "वीज: पथदिवा बंद",
    ),
    "Street Lighting and Electricity: Exposed wire / electrical hazard": (
        "बिजली: खुला तार / बिजली का खतरा",
        "वीज: उघडी तार / विजेचा धोका",
    ),
    "Public Health Services: Public health centre facility issue": (
        "स्वास्थ्य: स्वास्थ्य केंद्र की सुविधा",
        "आरोग्य: आरोग्य केंद्रातील सुविधा",
    ),
    "Public Health Services: Unsafe public sanitation condition": (
        "स्वास्थ्य: असुरक्षित सार्वजनिक स्वच्छता",
        "आरोग्य: असुरक्षित सार्वजनिक स्वच्छता",
    ),
    "Revenue and Land Records: Delayed certificate / record service": (
        "राजस्व: प्रमाणपत्र में देरी",
        "महसूल: प्रमाणपत्रास विलंब",
    ),
    "Revenue and Land Records: Land record correction request": (
        "राजस्व: भूमि अभिलेख सुधार",
        "महसूल: जमीन नोंद दुरुस्ती",
    ),
    "Rural Civic Services: Gram panchayat service issue": (
        "ग्रामीण सेवा: ग्राम पंचायत सेवा",
        "ग्रामीण सेवा: ग्रामपंचायत सेवा",
    ),
    "Municipal Civic Services: Public park / public space maintenance": (
        "नगर सेवा: उद्यान / सार्वजनिक स्थल",
        "नगर सेवा: उद्यान / सार्वजनिक जागा",
    ),
    "Women and Child Welfare: Women safety / harassment concern": (
        "महिला सुरक्षा / उत्पीड़न",
        "महिला सुरक्षा / छळ",
    ),
    "Women and Child Welfare: Child safety / protection concern": (
        "बाल सुरक्षा / संरक्षण",
        "बाल सुरक्षा / संरक्षण",
    ),
    "Social Welfare: Welfare scheme application delay": (
        "समाज कल्याण: योजना आवेदन में देरी",
        "समाजकल्याण: योजना अर्जास विलंब",
    ),
    "Education: Government school infrastructure issue": (
        "शिक्षा: सरकारी स्कूल की सुविधा",
        "शिक्षण: सरकारी शाळेतील सुविधा",
    ),
    "Transport: Bus stop / public transport facility issue": (
        "परिवहन: बस स्टॉप की सुविधा",
        "परिवहन: बस थांबा सुविधा",
    ),
    "Agriculture: Agricultural extension service request": (
        "कृषि: कृषि विस्तार सेवा",
        "कृषी: कृषी विस्तार सेवा",
    ),
    "Agriculture: Irrigation support / canal maintenance": (
        "कृषि: सिंचाई / नहर मरम्मत",
        "कृषी: सिंचन / कालवा दुरुस्ती",
    ),
    "Animal Husbandry: Veterinary service access issue": (
        "पशुपालन: पशु चिकित्सा सेवा",
        "पशुसंवर्धन: पशुवैद्यकीय सेवा",
    ),
    "Food and Civil Supplies: Ration shop service grievance": (
        "खाद्य आपूर्ति: राशन दुकान",
        "अन्न पुरवठा: रेशन दुकान",
    ),
    "Public Safety: Threat / immediate public safety concern": (
        "सार्वजनिक सुरक्षा: धमकी / तत्काल खतरा",
        "सार्वजनिक सुरक्षा: धमकी / तातडीचा धोका",
    ),
    "Disaster Management: Localised flooding / storm damage": (
        "आपदा प्रबंधन: जलभराव / तूफान से नुकसान",
        "आपत्ती व्यवस्थापन: पाणी साचणे / वादळाचे नुकसान",
    ),
    "District Coordination: Complaint routed to wrong department": (
        "जिला समन्वय: शिकायत गलत विभाग में गई",
        "जिल्हा समन्वय: तक्रार चुकीच्या विभागाकडे",
    ),
    "District Coordination: Repeated unresolved civic issue": (
        "जिला समन्वय: बार-बार की अनसुलझी समस्या",
        "जिल्हा समन्वय: वारंवार न सुटलेली समस्या",
    ),
    "Public Health Services: Confidential medical-service access concern": (
        "स्वास्थ्य: गोपनीय चिकित्सा सेवा",
        "आरोग्य: गोपनीय वैद्यकीय सेवा",
    ),
}


def category_labels(english_name: str) -> dict[Language, str]:
    """Return the EN/HI/MR labels of a category, using English where no translation exists."""
    hindi, marathi = _LABELS.get(english_name, (english_name, english_name))
    return {Language.EN: english_name, Language.HI: hindi, Language.MR: marathi}
