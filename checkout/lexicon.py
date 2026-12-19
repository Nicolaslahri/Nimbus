"""Bilingual lexicon (English, Devanagari Hindi, transliterated Hinglish) for the checkout engine.

Pure data plus a tiny token-phrase matcher. No network, no model. Phrases are matched on
normalised token sequences, longest phrase first, so "email address" is never read as "address".
Entries are `phrase|phrase|...` strings with a strength (0..1) for ambiguous single words.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache

# ----------------------------------------------------------------------------
# tokenisation

_DEVA_DIGITS = {ord(c): str(i) for i, c in enumerate("०१२३४५६७८९")}
_CAMEL = re.compile(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_NON_TOKEN = re.compile(r"[^\wऀ-ॿ]+", re.UNICODE)
_SYMBOLS = {"₹": " inr ", "$": " usd ", "€": " eur ", "£": " gbp ", "&": " and ", "@": " at "}
_PIECES = re.compile(r"[^\W\d_]+|\d+", re.UNICODE)


_PROTECT = re.compile(r"(?<![a-z])(?:PayPal|PhonePe|PayU|PayTM|ShopPay|ApplePay|GooglePay|AmazonPay|WhatsApp|JioMart|BigBasket|"
                      r"BookMyShow|MakeMyTrip|RedBus|BillDesk|CCAvenue|FreeCharge|MobiKwik|PhonePay|LazyPay|"
                      r"CashFree|RazorPay|PayZapp|GPay|BHIM|NetBanking|PinCode|ZipCode|OneTimePassword)", re.I)


def normalise(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "")
    text = text.translate(_DEVA_DIGITS)
    for k, v in _SYMBOLS.items():
        if k == "$":
            text = re.sub(r"\$(?=\s*\d)", v, text)  # currency only before a digit: ctl00$txtPin is an id
        else:
            text = text.replace(k, v)
    return text


@lru_cache(maxsize=16384)
def tokenize(text: str) -> tuple[str, ...]:
    """Lowercase tokens; splits camelCase, snake_case, [brackets], dashes; keeps Devanagari marks."""
    if not text:
        return ()
    text = normalise(text)
    text = _PROTECT.sub(lambda m: m.group(0).lower(), text)
    text = _CAMEL.sub(" ", text).replace("_", " ")
    out: list[str] = []
    for raw in _NON_TOKEN.split(text):
        raw = raw.strip().lower().replace("़", "")  # drop nukta so "फ़ोन" == "फोन"
        if not raw:
            continue
        pieces = _PIECES.findall(raw)
        if not pieces:
            pieces = [raw]
        # Devanagari combining marks are not \w: re-join runs split by marks
        out.extend([raw] if _has_deva(raw) else pieces)  # Devanagari marks are not \\w: keep the run whole
    return tuple(out)


def _has_deva(s: str) -> bool:
    return any("ऀ" <= c <= "ॿ" for c in s)


# ----------------------------------------------------------------------------
# phrase tables


@dataclass(frozen=True)
class Phrase:
    key: str
    tokens: tuple[str, ...]
    strength: float


def _L(spec: str, strength: float = 1.0) -> list[tuple[str, float]]:
    return [(p.strip(), strength) for p in spec.replace("\n", "").split("|") if p.strip()]


def _m(*parts: list[tuple[str, float]]) -> list[tuple[str, float]]:
    out: list[tuple[str, float]] = []
    for p in parts:
        out.extend(p)
    return out


def _build(table: dict[str, list[tuple[str, float]]]) -> dict[str, list[Phrase]]:
    out: dict[str, list[Phrase]] = {}
    for key, entries in table.items():
        for text, strength in entries:
            toks = tokenize(text)
            if toks:
                out.setdefault(toks[0], []).append(Phrase(key, toks, strength))
    for lst in out.values():
        lst.sort(key=lambda p: -len(p.tokens))
    return out


# Field semantics -------------------------------------------------------------------------------
FIELD_PHRASES: dict[str, list[tuple[str, float]]] = {
    "auth.password_new": _L(
        "new password|confirm password|confirm new password|re enter password|reenter password|retype password|"
        "create password|choose a password|choose password|set password|set a password|repeat password|"
        "नया पासवर्ड|पासवर्ड की पुष्टि|पासवर्ड बनाएं|naya password|password confirm"),
    "auth.password": _L(
        "password|passcode|pass word|pwd|passwd|pswd|current password|your password|mpin|m pin|"
        "पासवर्ड|कूटशब्द|पासकोड|paswd|paasword|apna password"),
    "auth.otp": _L(
        "otp|sms otp|phone sms otp|otp input|otp field|otp box|otp digit|one time password|one time passcode|one time code|verification code|sms code|login code|"
        "auth code|authentication code|confirmation code|6 digit code|4 digit code|"
        "ओटीपी|वन टाइम पासवर्ड|वेरिफिकेशन कोड|सत्यापन कोड|otp daalein|otp dalein|verify code|totp|2fa code|"
        "two factor code|sign in code|security pin"),
    "auth.captcha_answer": _L(
        "captcha|enter the characters|type the characters|characters you see|characters shown|"
        "verify you are human|not a robot|security check|are you human|verification image|text in the image|"
        "कैप्चा|type the text|enter the text shown"),
    "auth.identifier": _L(
        "email or phone|phone or email|mobile or email|email or mobile|email mobile|email or mobile number|"
        "mobile number or email|mobile number or email id|phone number or email|username or email|"
        "email or username|email address or phone|email or phone number|email id or mobile|mobile no or email|"
        "ईमेल या मोबाइल|मोबाइल या ईमेल|मोबाइल नंबर या ईमेल|email ya mobile|mobile ya email|identifier|"
        "email phone or username|username email or phone|phone email or username|email or mobile no"),
    "auth.username": _L(
        "username|user name|login name|login id|loginid|user id|userid|uid|यूज़रनेम|यूजरनेम|उपयोगकर्ता नाम|"
        "user naam|usernaam|login username"),
    "contact.email": _L(
        "email|e mail|mail id|email id|email address|emailid|e mail address|mail address|ईमेल|ई मेल|"
        "ईमेल आईडी|ईमेल पता|email daalein|apna email|your email"),
    "contact.phone_country": _L(
        "country code|dial code|isd|isd code|calling code|phone code|phone country|dialing code|देश कोड"),
    "contact.phone": _L(
        "phone|mobile|mobile number|mobile no|phone number|phone no|contact number|contact no|telephone|tel|"
        "cell phone|cellphone|whatsapp|whatsapp number|mob|mobno|mobileno|msisdn|phone num|mobile num|"
        "registered mobile|registered mobile number|मोबाइल|फोन|मोबाइल नंबर|फोन नंबर|दूरभाष|संपर्क नंबर|"
        "mobile nambar|phone nambar|apna mobile number|alternate phone|alternate mobile|alt phone|"
        "receiver phone|receiver s phone|recipient phone|rider phone"),
    "contact.first_name": _L(
        "first name|given name|forename|fname|firstname|पहला नाम|pehla naam|prenom|name first|given names"),
    "contact.last_name": _L(
        "last name|surname|family name|lname|lastname|उपनाम|antim naam|aakhri naam|name last|name family"),
    "contact.name": _m(
        _L("full name|your name|receiver s name|recipient s name|recipient name|receiver name|customer name|"
           "contact name|first and last name|fullname|person name|receiver|recipient|apna naam|aapka naam|"
           "पूरा नाम|आपका नाम|प्राप्तकर्ता का नाम|poora naam|pura naam|ship to name|bill to name|"
           "shipping name|billing name"),
        _L("name|नाम|naam", 0.55)),
    "contact.dob": _L(
        "date of birth|dob|birth date|birthday|birth day|birth month|birth year|जन्म तिथि|जन्मतिथि|janm tithi|"
        "year of birth|born on"),
    "contact.gender": _L("gender|sex|लिंग|ling|salutation|honorific"),
    "pax.name": _L(
        "passenger name|passenger s name|traveller name|traveler name|traveller s name|traveler s name|rider name|"
        "guest name|patient name|patient s name|attendee name|participant name|name of passenger|"
        "name of traveller|name of traveler|यात्री का नाम|यात्री नाम|yatri ka naam|yatri naam|pax name|"
        "passenger full name|guest full name"),
    "pax.age": _L("age|passenger age|traveller age|age of passenger|उम्र|आयु|umar|umr|age in years"),
    "pax.id": _L("id number|id proof number|identity number|passport number|passport no|aadhaar|aadhar|"
                 "aadhaar number|document number|photo id|आधार|पासपोर्ट|nationality"),
    "pax.count": _L("number of passengers|number of travellers|number of travelers|passengers|travellers|"
                    "travelers|guests|no of passengers|number of guests|adults|children|infants|"
                    "number of tickets|ticket quantity|यात्रियों की संख्या|rooms"),
    "pax.seat": _L("seat|seat number|seat no|select seat|choose seat|berth|berth preference|seat preference|"
                   "सीट|बर्थ|seat map"),
    "addr.line2": _L(
        "address line 2|address line two|address 2|addr2|line 2|addressline2|area|locality|sector|colony|"
        "area street|street area|area street sector village|area sector|area locality|village|neighbourhood|"
        "neighborhood|mohalla|gali|ward|road name|area colony|इलाका|क्षेत्र|मोहल्ला|गली|कॉलोनी|"
        "apartment suite|suite|street 2|extended address|sublocality|आस पास का क्षेत्र|area colony street sector village"),
    "addr.flat": _L(
        "flat|house no|house number|flat no|flat number|door no|door number|flat house no|flat house no building|"
        "flat house no floor building|house flat|floor|flat house floor|flat floor|house building|"
        "building no|plot no|plot number|unit no|unit number|मकान नंबर|फ्लैट|मकान|makaan number|makan number|"
        "ghar number|house no building name|flat no building name|house door|room number|room no|"
        "flat building|flat house|flat building company apartment|flat house no building company apartment"),
    "addr.society": _L(
        "society|building name|apartment name|complex|project name|society name|building|apartment|"
        "society building|building society|apartment building|सोसायटी|बिल्डिंग|भवन|इमारत|housing society|"
        "company apartment|company building apartment|company or apartment"),
    "addr.tower": _L("tower|block|wing|tower block|block tower|tower wing|टावर|ब्लॉक"),
    "addr.landmark": _L(
        "landmark|nearby|near by|famous place|nearby landmark|near landmark|प्रमुख स्थान|लैंडमार्क|निशान|"
        "pass ka|paas ka|nearby place|nearest landmark"),
    "addr.city": _L(
        "city|town|district|city town|city district|town city|city village|city or town|शहर|नगर|जिला|"
        "shehar|sheher|city name|nagar|zila|taluka|tehsil|सिटी|village or town|suburb"),
    "addr.state": _L(
        "state|province|state union territory|state province|state region|state county|state or province|"
        "राज्य|प्रदेश|rajya|pradesh|state name|state ut|state or region|prefecture|union territory|county"),
    "addr.pincode": _m(
        _L("pin code|pincode|zip|zip code|zipcode|postal code|postcode|postal|post code|पिन कोड|पिनकोड|"
           "डाक कोड|pin number|pin no|delivery pincode|delivery pin|area pincode|postalcode|zip postal code|"
           "zip or postal code|6 digit pin|6 digit pincode|pin zip|post zip|postal zip code|zip code postal|"
           "area pin|area pin code|locality pin|local pin|your pin|enter pin|enter your pin|home pin|shipping pin|billing pin|"
           "ship to pin|deliver to pin"),
        _L("pin|पिन", 0.6)),
    "addr.country": _m(
        _L("country|nation|देश|desh|country region|country or region|country territory|ctry|"
           "country of residence|ship to country|billing country|shipping country"),
        _L("region", 0.4)),
    "addr.company": _L("company|company name|organisation|organization|business name|firm|कंपनी|"
                       "कंपनी का नाम|business|employer|institution"),
    "addr.gst": _L("gst|gstin|gst number|gst no|tax id|vat|vat number|gstin number|tax number|जीएसटी|ein"),
    "addr.label": _L("save as|address type|address label|type of address|home work other|tag this location|"
                     "save address as|address tag|label address|add address label|save this address as|"
                     "add a label|nickname|address nickname|label as|tag as|इस रूप में सहेजें|addrtype|addresstype|addr type|"
                     "addr label|addrlabel|location type|type of location|पते का प्रकार"),
    "addr.search": _L(
        "search for area|search location|search your location|search address|enter your location|"
        "enter delivery location|delivery location|find location|locate me|search for your area|apna area|"
        "search for an area|search for a location|search area|search for locality|detect location|"
        "use current location|where to deliver|delivering to|select location|choose location|"
        "select your location|set location|set delivery location|apna location|enter area|enter locality|"
        "enter area or society|search society|आपका स्थान|स्थान खोजें|अपना स्थान|लोकेशन|location|deliver to|"
        "find your location|enter location|enter your area|search for area street name"),
    "addr.instructions": _L(
        "delivery instructions|instructions for delivery|delivery note|leave at|gate code|special instructions|"
        "add note for rider|note for rider|delivery notes|rider instructions|delivery instruction|"
        "driver instructions|access code|buzzer code|add instructions|डिलीवरी निर्देश|delivery nirdesh|"
        "how to reach|additional address details|extra instructions"),
    "addr.default": _L(
        "make this my default|set as default|default address|use as default|make default|set as my default|"
        "save as default|मेरा डिफ़ॉल्ट पता|डिफ़ॉल्ट|default pata|use as my default|set this as default|"
        "mark as default"),
    "addr.ship_different": _L(
        "ship to a different address|different shipping address|ship to different address|"
        "deliver to a different address|use a different address|add a new address|enter a new address|"
        "add new address|नया पता|naya pata"),
    "addr.same_as_shipping": _L(
        "billing address same as shipping|same as shipping|same as delivery|billing same as|"
        "use shipping address|my billing and shipping|billing and shipping address are the same|"
        "same as shipping address|billing address is same|same billing address|same as delivery address|"
        "use delivery address|बिलिंग पता समान|शिपिंग पते के समान|billing aur shipping same"),
    "addr.line1": _m(
        _L("address line 1|address line one|address 1|addr1|line 1|street address|street|house no and street|"
           "street name|street and number|address line|addressline1|full address|complete address|"
           "delivery address|shipping address|billing address|street address or po box|po box|"
           "house number and street name|number and street|street 1|पूरा पता|पते की पंक्ति|पता पंक्ति|"
           "poora pata|pura pata|apna pata|address detail|address details|house address|home address|"
           "office address|permanent address|current address|residential address|postal address|"
           "mailing address|detailed address|enter address|pata daalein|pata likhein|पता दर्ज करें|"
           "पता लिखें|address and street|house and street"),
        _L("address|addr|पता|pata|सड़क|sadak|सड़क का नाम|road|street road", 0.75)),
    "pay.card.number": _m(
        _L("card number|credit card number|debit card number|cc number|ccnumber|card no|card num|cardnumber|"
           "credit debit card number|credit or debit card number|कार्ड नंबर|कार्ड संख्या|number on card|"
           "cc num|cc no|ccnum|ccnumber|ccn|card digits|16 digit card number|enter card number|kard nambar|card nambar|"
           "card ka number|cardnum|credit card no|debit card no|card information|card info"),
        _L("card", 0.5)),
    "pay.card.expiry_month": _m(
        _L("expiry month|exp month|expiration month|expire month|valid month|cc exp month|card month|"
           "expiry mm|exp mm|expirymonth|expmonth|ccexpmonth|ccexpmon|expmon|ccexpmm|cc month|month of expiry|month expiry|"
           "महीना|माह|mahina|exp mon|expiry mon|expiration mon"),
        _L("month|mm|mon", 0.45)),
    "pay.card.expiry_year": _m(
        _L("expiry year|exp year|expiration year|expire year|valid year|cc exp year|card year|expiry yy|"
           "exp yy|expiryyear|expyear|ccexpyear|ccexpyr|expyr|ccexpyy|cc year|year of expiry|year expiry|वर्ष|साल|saal|exp yr|"
           "expiry yr|expiration yr"),
        _L("year|yy|yyyy|yr", 0.45)),
    "pay.card.expiry": _L(
        "expiry|expiry date|expiration|expiration date|exp date|valid thru|valid through|mm yy|mm yyyy|expires|"
        "expire|valid till|समाप्ति तिथि|वैधता|expiry mm yy|expiry date mm yy|exp|expdate|cc exp|ccexp|"
        "card expiry|card expiration|valid upto|valid up to|expires on|mmyy|validity|samapti tithi|"
        "date of expiry|ex date|card exp|thru"),
    "pay.card.cvv": _L(
        "cvv|cvc|csc|ccvv|cvv2|cvc2|security code|card security code|card verification|card code|cid|"
        "verification value|सीवीवी|सुरक्षा कोड|cvv number|cvv code|cvc code|cvn|card verification value|"
        "card verification code|card security|3 digit code|security number|cvv daalein|cvv no|cv2|"
        "csc cvv|card cvv|card cvc|cvcode|card sec code"),
    "pay.card.name": _L(
        "name on card|cardholder name|card holder name|cardholder|card holder|name as on card|cc name|"
        "card name|ccname|nameoncard|कार्ड धारक का नाम|card par naam|card pe naam|name on credit card|"
        "name on debit card|cardholder s name|card holders name|card owner|card owner name|holder name|"
        "name printed on card|name as it appears on card|name as on the card|cardholder full name|"
        "card dharak ka naam|cc holder|cc owner|cc given name|cc family name|card given name|"
        "card family name|card first name|card last name"),
    "pay.upi.vpa": _L(
        "upi id|upi|vpa|virtual payment address|payment address|upi handle|enter upi|upi address|यूपीआई आईडी|"
        "upi id daalein|vpa upi id|enter upi id|enter vpa|your upi id|upi id vpa|यूपीआई|upi vpa|vpa id|"
        "payer vpa|payer upi|यूपीआई पता|upi pata|bhim upi"),
    "pay.method": _L(
        "payment method|payment mode|pay using|pay with|select payment|choose payment|payment option|"
        "payment options|how would you like to pay|भुगतान विधि|भुगतान का तरीका|payment ka tarika|"
        "bhugtan vidhi|payment methods|select payment method|choose a payment method|choose how to pay|"
        "instrument|payment instrument|instrument row selection|ppw instrument|"
        "pay by|payment type|preferred payment|saved payment|saved cards|saved upi|more payment options|"
        "other payment options|भुगतान विकल्प|भुगतान माध्यम|bhugtan ka tarika|bhugtan vikalp|"
        "select a payment method|mode of payment"),
    "pay.amount": _L(
        "amount|enter amount|recharge amount|add amount|topup amount|top up amount|bill amount|amount to pay|"
        "pay amount|राशि|रकम|rashi|amount daalein|enter recharge amount|enter the amount|amount to add|"
        "amount to recharge|custom amount|other amount|enter bill amount|payable amount|amount payable|"
        "amount inr|amount rs|amount in rupees|how much|कितना|रिचार्ज राशि|राशि दर्ज करें|धनराशि|amt|"
        "pay what you want|name your price|your price|suggested amount|donation amount|deposit amount|"
        "wallet amount|load amount|transfer amount|send amount"),
    "pay.bank": _L("select bank|choose bank|bank name|your bank|select your bank|choose your bank|"
                   "अपना बैंक चुनें|bank chunein|apna bank|बैंक"),
    "pay.use_wallet": _L(
        "use wallet|wallet balance|use points|use credits|redeem points|pay with balance|use gift card balance|"
        "use paytm balance|apply balance|use my balance|use store credit|use reward points|use loyalty points|"
        "pay using wallet|use cashback|use super coins|use supercoins|use pay balance|use amazon pay balance|"
        "वॉलेट बैलेंस|वॉलेट|wallet se"),
    "promo.code": _L(
        "coupon|coupon code|promo|promo code|promotion code|discount code|voucher|voucher code|gift card code|claim code|claimcode|enter code|"
        "gift code|referral code|offer code|apply code|कूपन|कूपन कोड|प्रोमो कोड|have a coupon|"
        "have a promo code|enter coupon|enter promo|enter voucher|enter discount|have a code|"
        "gift card or promotional code|gift card or promo code|promo or gift card|add a promo code|"
        "add promo code|discount|redeem code|referral|invite code|promocode|couponcode|"
        "have a discount code|discount or gift card|gift certificate|coupon daalein|promo code daalein"),
    "tip.amount": _L(
        "tip|gratuity|donation|donate|round up|add a tip|tip your|tip amount|rider tip|delivery tip|"
        "tip your delivery partner|tip the driver|driver tip|add tip|टिप|दान|tip dein|charity"),
    "order.note": _L(
        "order note|note to seller|gift message|message|cooking instructions|special requests|order notes|"
        "note|notes|comment|comments|special request|add a note|message to seller|seller note|"
        "personalisation|personalization|engraving|monogram|custom text|gift note|special instruction|"
        "नोट|संदेश|टिप्पणी|order comments|add cooking instructions|remarks|additional notes|"
        "additional information"),
    "bill.consumer_no": _L(
        "consumer number|consumer no|consumer id|account number|account no|customer id|customer number|"
        "k number|ca number|subscriber id|service number|connection number|rr number|bill number|"
        "meter number|policy number|loan account|dth id|viewing card number|customer id ca number|"
        "उपभोक्ता संख्या|उपभोक्ता नंबर|ग्राहक संख्या|खाता संख्या|कनेक्शन नंबर|upbhokta sankhya|"
        "customer no|account id|acct no|acct number|subscriber number|subscriber no|rr no|service no|"
        "connection no|service id|connection id|k no|ca no|ivrs number|bp number|business partner number|"
        "bill id|bill no|biller id|reference number|reference no|crn|customer reference number|meter no|"
        "msn|policy no|loan number|loan no|बिल संख्या|खाता नंबर|lpg id|consumer|broadband id|"
        "landline number|customer account number|consumer a c no|sa number|unique account number|"
        "consumer number daalein|bijli bill number"),
    "bill.biller": _L(
        "biller|select biller|operator|select operator|service provider|provider|board|electricity board|"
        "discom|your operator|choose operator|choose biller|select your biller|select your operator|"
        "select provider|select service provider|ऑपरेटर|सेवा प्रदाता|बिजली बोर्ड|कंपनी चुनें|operator chunein|"
        "biller chunein|apna operator|electricity provider|water board|gas provider|telecom operator|"
        "dth operator|broadband provider|isp|insurer|select company|biller name|operator name|"
        "provider name|board name|utility provider"),
    "bill.region": _L(
        "circle|telecom circle|bill region|select circle|choose circle|circle chunein|सर्कल|सर्किल|"
        "apna circle|select your circle|your circle|operator circle|service area|billing area|zone|division|"
        "sub division|subdivision|section office"),
    "plan.choice": _L(
        "plan|recharge plan|select plan|select a plan|choose a plan|choose your plan|subscription plan|"
        "membership|tier|billing cycle|plan type|prepaid plan|postpaid plan|data pack|validity pack|"
        "talktime plan|popular plans|all plans|unlimited plans|प्लान|रिचार्ज प्लान|प्लान चुनें|"
        "plan chunein|apna plan|plans|frequency|delivery frequency|subscription frequency|billing frequency|"
        "how often|repeat every|repeat delivery|kitni baar|कितनी बार|आवृत्ति"),
    "search.query": _L(
        "search|search for|search products|search for products|find|what are you looking for|looking for|query|"
        "keyword|keywords|खोजें|सर्च|khojein|search karein|kya dhundh rahe|search here|search items|"
        "search anything|search for products brands and more|search store|search the store|find products|"
        "type to search|dhundhein|dhoondhein|kya chahiye|खोज|ढूंढें|क्या ढूंढ रहे हैं|search box|searchbox|"
        "search bar|searchbar|search input|searchterm|search term|search query|searchquery|find a product|"
        "search for medicines|search for medicine|search for restaurants and dishes|search for dishes|"
        "search for groceries|search for a product|search for items|search for brands|search 1mg"),
    "qty": _L(
        "quantity|qty|number of items|pieces|number of pieces|item quantity|order quantity|नग|मात्रा|matra|"
        "quantity of|how many|kitne|कितने|units|no of items|number of units|select quantity|"
        "choose quantity|enter quantity|update quantity|change quantity|increase quantity|decrease quantity|"
        "pcs|item count|मात्रा चुनें|matra chunein"),
    "variant.size": _L(
        "size|select size|choose size|uk size|us size|shoe size|साइज़|साइज|आकार|size chart|your size|"
        "pick a size|clothing size|waist size|eu size|size selector|size chunein|apna size|sizes|"
        "size guide|size options"),
    "variant.color": _L(
        "color|colour|shade|रंग|rang|select color|select colour|choose color|choose colour|pick a color|"
        "colors|colours|shades|color selector|colour selector|shade chunein|rang chunein|color chunein|"
        "colour name|color name|swatch"),
    "variant.option": _L(
        "variant|option|pack size|weight|storage|capacity|model|style|flavour|flavor|pack of|edition|"
        "configuration|ram|memory|material|finish|select variant|choose variant|select option|choose option|"
        "select weight|choose weight|select pack|choose pack|pack|variants|options|cut|cut type|"
        "cooking preference|preparation|spice level|add ons|addons|toppings|crust|sauce|"
        "strength|dosage|strip|pack options"),
    "slot.choice": _L(
        "delivery slot|time slot|select slot|choose slot|slot|delivery time|schedule delivery|delivery window|"
        "pickup time|समय स्लॉट|delivery ka samay|slot chunein|delivery date|select delivery slot|"
        "choose delivery slot|select time slot|choose time slot|select a slot|choose a slot|"
        "select a time slot|choose a time slot|pick a slot|pick a time|pick a time slot|schedule|"
        "scheduled delivery|deliver now|deliver later|deliver at|time window|delivery time window|"
        "select time|choose time|select a time|choose a time|समय चुनें|स्लॉट|samay chunein|"
        "choose delivery date and time|select date and time"),
    "shipping.option": _L(
        "shipping method|shipping option|shipping speed|delivery option|delivery method|delivery type|"
        "standard shipping|express shipping|shipping|choose delivery|डिलीवरी विकल्प|shipping methods|"
        "shipping options|delivery options|delivery methods|standard delivery|express delivery|"
        "free delivery|free shipping|store pickup|click and collect|collect in store|home delivery|"
        "delivery mode|delivery or pickup|pickup or delivery|होम डिलीवरी|स्टोर पिकअप|delivery chunein|"
        "delivery vikalp|shipping vikalp|select shipping|choose shipping|delivery speed|"
        "delivery preference|fulfilment method|fulfillment method|how would you like to receive"),
    "consent.terms": _L(
        "agree|terms|terms and conditions|terms of service|i accept|i agree|i have read|conditions of use|"
        "privacy policy|accept terms|स्वीकार|सहमत|नियम और शर्तें|main sehmat hoon|sahmat|i authorise|"
        "i authorize|terms conditions|terms of use|terms and privacy|tos|t c|t and c|tnc|i understand|"
        "i confirm|i consent|i acknowledge|मैं सहमत हूँ|मैं सहमत हूं|मैंने पढ़ लिया|mai sehmat hoon|"
        "main sehmat hu|maine padh liya|i have read and agree|i have read and accept|"
        "by placing your order you agree|by continuing you agree|by clicking you agree"),
    "consent.marketing": _L(
        "newsletter|offers|promotional|promotions|marketing|updates|deals|email me|send me offers|"
        "receive updates|subscribe to|keep me posted|sms updates|whatsapp updates|whatsapp notifications|"
        "get notified|opt in|opt-in|ऑफर्स|प्रचार|अपडेट|offers ke liye|offers aur updates|send me updates|"
        "send me news|send me deals|receive offers|email updates|email offers|text me|text me offers|"
        "notify me|notifications|exclusive offers|special offers|latest offers|promotional emails|"
        "marketing emails|marketing communications|communication preferences|ऑफर और अपडेट|नोटिफिकेशन|"
        "न्यूज़लेटर|mujhe offers bhejein|offers bhejein|updates bhejein|whatsapp par updates|"
        "i would like to receive|i d like to receive|keep me updated|stay in touch|sign me up for"),
    "consent.save_info": _L(
        "save this information|save my info|save info for next time|save my details|save for faster checkout|"
        "save this info|save my information|save information|save details|save for next time|"
        "remember my details|remember my info|faster checkout|save this information for faster checkout|"
        "save this information for next time|save my information for faster checkout|"
        "meri jaankari save karein|details save karein|मेरी जानकारी सहेजें|जानकारी सहेजें|विवरण सहेजें|"
        "save to my account|save contact info|save contact information"),
    "consent.save_card": _L(
        "save card|securely save|save this card|remember this card|save card for future|store card|tokenize|"
        "card save karein|कार्ड सेव|save card details|save card info|save my card|save my card details|"
        "save this card for future payments|save this card for faster checkout|save this card securely|"
        "save card as per rbi guidelines|save as per rbi|rbi guidelines|securely save my card|"
        "securely save card|save upi|save upi id|save this upi|save vpa|save for future payments|"
        "save for faster payments|save payment method|save this payment method|save payment info|"
        "save my payment|remember payment method|remember my payment|store payment method|tokenise|"
        "card on file|कार्ड सहेजें|कार्ड को सुरक्षित सहेजें|card yaad rakhein"),
    "consent.create_account": _L(
        "create an account|create account|sign me up|register account|save and create account|"
        "account banayein|खाता बनाएं|खाता बनाएँ|create a new account|create my account|create your account|"
        "make an account|set up an account|open an account|register me|become a member|yes create an account|"
        "create account for faster checkout|create an account for faster checkout|register karein|"
        "नया खाता बनाएं|रजिस्टर करें"),
    "consent.recurring": _L(
        "auto renew|auto renewal|autopay|recurring|auto pay|subscription terms|mandate|standing instruction|"
        "auto debit|ऑटो पे|ऑटो रिन्यू|automatic renewal|automatically renew|renews automatically|"
        "recurring payment|recurring payments|recurring charge|recurring billing|set up autopay|"
        "enable autopay|enable auto renew|enable auto debit|upi autopay|upi mandate|e mandate|emandate|"
        "nach|enach|cancel anytime|until cancelled|until canceled|until you cancel|ऑटो डेबिट"),
    "auth.remember_me": _L(
        "remember me|don t require otp|do not require otp|don t ask for otp|do not ask for otp|keep me signed in|keep me logged in|stay signed in|stay logged in|trust this device|"
        "don t ask again|mujhe yaad rakhein|logged in rahein|trust this browser|"
        "keep me signed in on this device|remember this device|remember this browser|remember my login|"
        "do not ask again|trusted device|trust device|mujhe login rakhein|मुझे याद रखें|लॉग इन रहें|"
        "दोबारा न पूछें|फिर से न पूछें"),
    "upsell.addon": _L(
        "add protection|insurance|add gift wrap|gift wrap|gift|add on|add ons|protection plan|warranty|"
        "extended warranty|add express|flight insurance|trip protection|cancellation cover|add insurance|"
        "add warranty|add protection plan|add a protection plan|add gift message|add a gift message|"
        "add gift receipt|add to your order|add to order|frequently bought together|bought together|"
        "complete the look|add a dessert|add dessert|add a drink|add extra|add extras|add more to save|"
        "बीमा|वारंटी|गिफ्ट रैप|सुरक्षा योजना|प्रोटेक्शन|इंश्योरेंस|उपहार|गिफ्ट|ऐड ऑन|bima|"
        "gift wrap jodein|protection jodein|insurance jodein|auto upgrade|auto upgradation|autoupgradation|"
        "consider for upgrade|upgrade my|free upgrade|upgrade to|upgradation"),
    "file.prescription": _L(
        "prescription|upload prescription|rx|doctor s prescription|upload photo of prescription|पर्चा|purcha|"
        "doctor prescription|upload your prescription|upload a prescription|attach prescription|"
        "add prescription|prescription upload|valid prescription|rx required|rx upload|upload rx|"
        "डॉक्टर का पर्चा|पर्ची|प्रिस्क्रिप्शन|parchi|doctor ka purcha|saved prescription|new prescription|"
        "rxopt|rx option|rx options|rx choice"),
    "file.upload": _L(
        "upload|choose file|attach|browse|document|id proof upload|upload file|upload document|upload image|"
        "upload photo|upload a file|upload a document|upload an image|upload a photo|attach file|"
        "attach a file|attach document|attach image|attach photo|browse files|drag and drop|"
        "drop file here|choose a file|choose files|take photo|फाइल चुनें|फाइल अपलोड करें|"
        "दस्तावेज़ अपलोड करें|तस्वीर अपलोड करें|फोटो अपलोड करें|file chunein|document upload karein|"
        "photo upload karein"),
    "gate.age": _L(
        "age gate|are you over 18|are you 18|are you 21|over 18|over 21|i am over 18|i am 18|i am 21|"
        "i m over 18|i confirm i am over 18|i confirm i am 18|legal drinking age|of legal age|"
        "verify your age|verify age|age verification|confirm your age|enter your age|आयु सत्यापन|"
        "उम्र सत्यापित करें|क्या आप 18 से अधिक हैं|18 साल से ऊपर|18 वर्ष से अधिक"),
    "travel.origin": _m(
        _L("source|leaving from|origin|departure city|pickup|pickup location|from station|boarding point|"
           "going from|कहाँ से|कहां से|kahan se|kahaan se|departing from|depart from|from city|from airport|"
           "where from|starting point|pick up|pick up location|pickup point|pick up point|pickup address|"
           "origin city|origin airport|origin station|source city|source station|source location|"
           "boarding station|boarding city|प्रस्थान|प्रस्थान स्थान|kahan se jana hai|kahan se chalna hai"),
        _L("from|leaving|departure", 0.55)),
    "travel.destination": _m(
        _L("destination|going to|arriving|dropoff|drop location|where to|to station|dropping point|"
           "कहाँ तक|कहाँ जाना|कहां तक|कहां जाना|kahan jana|kahan tak|drop off|drop off location|dropoff location|"
           "to city|to airport|where are you going|destination city|destination airport|destination station|"
           "destination location|drop address|drop point|dropping station|गंतव्य|गंतव्य स्थान|"
           "kahan jana hai|kahan jaana hai"),
        _L("to|arrival", 0.55)),
    "travel.date": _m(
        _L("departure date|journey date|travel date|return date|check in|check out|date of journey|onward|"
           "जाने की तारीख|यात्रा की तारीख|तारीख|tarikh|tareekh|date of travel|date of departure|depart date|"
           "departing on|onward date|onward journey|return journey|returning on|checkin|checkout|"
           "check in date|check out date|arrival date|pick a date|select a date|choose a date|select date|"
           "choose date|when do you want to travel|तिथि|कब जाना है|jaane ki tarikh|yatra ki tarikh|depart"),
        _L("date", 0.5)),
    "travel.class": _L(
        "class|travel class|cabin|coach|quota|cabin class|seat class|ticket class|journey class|"
        "reservation class|coach type|train class|flight class|क्लास|श्रेणी|कोटा|class chunein|quota chunein"),
}

# Option vocabularies used to classify select/choice groups by their options ---------------------

INDIAN_STATES = frozenset(" ".join(tokenize(s)) for s in (
    "andhra pradesh|arunachal pradesh|assam|bihar|chhattisgarh|goa|gujarat|haryana|himachal pradesh|jharkhand|"
    "karnataka|kerala|madhya pradesh|maharashtra|manipur|meghalaya|mizoram|nagaland|odisha|punjab|rajasthan|"
    "sikkim|tamil nadu|telangana|tripura|uttar pradesh|uttarakhand|west bengal|delhi|jammu and kashmir|"
    "ladakh|puducherry|chandigarh|andaman and nicobar islands|lakshadweep|new delhi|california|texas|"
    "new york|florida|washington|illinois|ohio|georgia|michigan|virginia|ontario|quebec|british columbia|"
    "alberta|new south wales|queensland|उत्तर प्रदेश|महाराष्ट्र|दिल्ली|कर्नाटक|गुजरात|राजस्थान".split("|")))

COUNTRY_WORDS = frozenset(" ".join(tokenize(s)) for s in (
    "india|united states|usa|united kingdom|uk|canada|australia|germany|france|singapore|uae|"
    "united arab emirates|japan|china|saudi arabia|nepal|bangladesh|sri lanka|pakistan|italy|spain|"
    "netherlands|brazil|mexico|new zealand|south africa|ireland|malaysia|indonesia|thailand|philippines|"
    "vietnam|russia|turkey|भारत|अमेरिका|ब्रिटेन|कनाडा".split("|")))

MONTH_WORDS = frozenset("january february march april may june july august september october november december "
                        "jan feb mar apr jun jul aug sep sept oct nov dec".split())

PAYMENT_OPTION_WORDS = frozenset(" ".join(tokenize(s)) for s in (
    "upi|credit card|debit card|card|cards|net banking|netbanking|internet banking|wallet|wallets|"
    "cash on delivery|cod|pay on delivery|emi|pay later|paytm|phonepe|google pay|gpay|amazon pay|bhim|"
    "gift card|credit or debit card|credit debit card|bnpl|यूपीआई|कार्ड|नेट बैंकिंग|वॉलेट|"
    "कैश ऑन डिलीवरी|डिलीवरी पर भुगतान|ईएमआई|paypal|apple pay|shop pay|klarna|afterpay|"
    "cards credit debit|upi apps|pay with upi|pay with card|pay with cod|bank transfer".split("|")))

ADDRESS_LABEL_WORDS = frozenset("home work office other hotel friend family घर ऑफिस कार्यालय अन्य दफ्तर".split())
FREQUENCY_WORDS = frozenset("daily weekly fortnightly biweekly monthly alternate alternative weekdays weekends custom everyday हर रोज रोज़ाना साप्ताहिक मासिक".split())
SLOT_WORDS = frozenset("today tomorrow morning afternoon evening night asap am pm आज कल सुबह दोपहर शाम रात".split())
SHIPPING_WORDS = frozenset("standard express shipping delivery pickup collect overnight same next".split())
SIZE_WORDS = frozenset("xxs xs s m l xl xxl xxxl 2xl 3xl 4xl small medium large free onesize".split())
COLOR_WORDS = frozenset("black white red blue green yellow orange purple pink brown grey gray silver gold beige "
                        "navy maroon cream teal olive khaki lavender mint rose peach काला सफेद लाल नीला हरा "
                        "पीला गुलाबी भूरा".split())
GENDER_WORDS = frozenset("male female man woman mr mrs ms miss पुरुष महिला".split())
PLAN_WORDS = frozenset("monthly annual yearly quarterly weekly individual duo family student premium basic "
                       "standard plus pro lite".split())

# Buttons / controls ---------------------------------------------------------------------------

BUTTON_PHRASES: dict[str, list[tuple[str, float]]] = {
    "pay": _L(
        "pay|purchase|pay now|pay securely|pay securely now|pay with|pay and place order|place order|place your order|"
        "place your order and pay|place my order|complete order|complete purchase|complete payment|"
        "complete my order|complete my purchase|confirm order|confirm and pay|confirm payment|"
        "confirm and place order|confirm purchase|submit order|submit payment|make payment|make payment now|"
        "proceed to pay|authorize payment|authorise payment|order now|pay inr|pay rs|pay usd|pay eur|"
        "pay gbp|pay total|pay balance|pay bill|pay in full|pay online|pay amount|review and place order|"
        "agree and pay|agree and place order|accept and pay|continue to pay|continue and pay|"
        "भुगतान करें|ऑर्डर करें|ऑर्डर दें|भुगतान करे|bhugtan karein|order karein|payment karein|"
        "ऑर्डर कन्फर्म करें|अभी भुगतान करें|पे करें|अभी पे करें|bhugtaan karein|abhi bhugtan karein|"
        "pay karein|order place karein|order confirm karein|भुगतान की पुष्टि करें|ऑर्डर की पुष्टि करें|"
        "ऑर्डर प्लेस करें|पेमेंट करें|bill bharein|बिल भरें|बिल का भुगतान करें|buy and pay|pay and confirm|"
        "pay to confirm"),
    "dispatch": _L(
        "book ride|book now|request ride|request uber|choose driver|choose ubergo|choose uber|choose premier|choose ola|choose auto|choose bike|choose mini|confirm pickup|confirm ride|send request|"
        "send upi request|send payment request|request payment|collect request|add money|add funds|top up|"
        "topup|load money|recharge now|start free trial|start trial|start my trial|try it free|try for free|start membership|join now|"
        "subscribe|upgrade now|confirm booking|book tickets|book ticket|get tickets|book seat|reserve|"
        "place bid|donate now|send money|transfer|राइड बुक करें|टिकट बुक करें|पैसे जोड़ें|रिचार्ज करें|"
        "ride book karein|paise add karein|recharge karein|book cab|book a cab|book a ride|book taxi|"
        "book auto|book bike|confirm uber|confirm auto|confirm cab|confirm taxi|request cab|request auto|"
        "request taxi|choose ride|confirm and book|book and pay|pay and book|reserve now|reserve table|"
        "book room|book hotel|book flight|book bus|book train|book movie|book appointment|book slot|"
        "book consultation|book test|book lab test|send now|request money|add cash|add balance|"
        "add to wallet|add wallet money|add money to wallet|load wallet|top up wallet|top up now|"
        "recharge wallet|start subscription|start my subscription|start plan|begin trial|begin free trial|"
        "activate plan|activate subscription|activate membership|buy plan|buy subscription|"
        "buy membership|buy pass|buy ticket|buy tickets|बुक करें|अभी बुक करें|कैब बुक करें|"
        "रिक्वेस्ट भेजें|पैसे मांगें|पैसे भेजें|वॉलेट में पैसे जोड़ें|ट्रायल शुरू करें|सब्सक्राइब करें|"
        "book karein|abhi book karein|cab book karein|request bhejein|paise bhejein|"
        "subscribe karein|trial shuru karein|claim free trial|try free for 30 days"),
    "advance": _L(
        "continue|next|proceed|proceed to checkout|checkout|check out|save and continue|save address|"
        "deliver here|deliver to this address|use this address|use this payment method|select|confirm|done|"
        "submit|go|verify|get otp|send otp|login|log in|sign in|view cart|go to cart|add to cart|add to bag|"
        "add to basket|add|search|find|check|check availability|check pincode|confirm location|"
        "confirm and proceed|confirm location and proceed|next step|review order|review your order|"
        "continue to payment|continue to review|आगे बढ़ें|जारी रखें|आगे|अगला|सबमिट|सहेजें|लॉगिन|साइन इन|"
        "ओटीपी भेजें|खोजें|कार्ट में जोड़ें|aage badhein|jaari rakhein|agla|agle|otp bhejein|login karein|"
        "proceed to payment|proceed to buy|continue to checkout|use this card|use this upi|select address|"
        "select this address|select slot|select payment|select seats|select seat|select tickets|select plan|"
        "choose plan|confirm seats|confirm address|confirm slot|confirm details|confirm passengers|save|"
        "save details|update|update cart|add address|add new address|add a new address|add card|add new card|"
        "add upi|add upi id|fetch bill|fetch details|get details|get bill|view plans|view bill|view details|"
        "show plans|browse plans|proceed to review|continue to summary|next page|"
        "continue karein|proceed karein|next karein|confirm karein|verify karein|save karein|submit karein|"
        "bill dekhein|plan dekhein|चुनें|पुष्टि करें|सत्यापित करें|कार्ट देखें|जोड़ें|डालें|चेक करें|"
        "जांचें|बिल देखें|प्लान देखें|कन्फर्म|वेरिफाई|सेव"),
    "backward": _L(
        "back|go back|previous|edit cart|edit|change|change address|change payment|return to cart|"
        "back to cart|back to shop|continue shopping|cancel|वापस|पीछे|wapas|peeche|badlein|back to home|"
        "back to previous|back to address|back to payment|back to review|back to login|back to search|"
        "back to results|back to product|back to store|return|return to shop|return to store|edit order|"
        "edit address|edit payment|edit details|edit passengers|edit traveller|change slot|change delivery|"
        "change delivery address|change delivery slot|change shipping|change payment method|change card|"
        "change plan|change seat|change seats|change date|change location|change pincode|modify|"
        "modify order|modify cart|वापस जाएं|पीछे जाएं|पिछला|संपादित करें|बदलें|पता बदलें|भुगतान बदलें|"
        "खरीदारी जारी रखें|रद्द करें|wapas jayein|peeche jayein|pichla|pata badlein|bhugtan badlein|"
        "kharidari jaari rakhein|go back to cart|go to previous"),
    "destructive": _L(
        "remove|delete|clear cart|empty cart|remove item|cancel order|cancel booking|deactivate|unsubscribe|"
        "logout|log out|sign out|हटाएं|हटाएँ|डिलीट|रद्द करें|निकालें|hatayein|radd karein|delete karein|"
        "remove from cart|remove from bag|remove from basket|remove from wishlist|remove address|"
        "remove card|remove upi|remove payment method|remove coupon|remove promo|remove code|remove offer|"
        "remove all|delete address|delete card|delete upi|delete account|delete my account|delete all|"
        "clear all|clear bag|clear basket|clear wishlist|clear history|empty bag|empty basket|"
        "cancel subscription|cancel membership|cancel plan|cancel trial|cancel ride|cancel trip|"
        "cancel ticket|cancel appointment|cancel reservation|cancel payment|deactivate account|"
        "close account|unlink|unlink account|unlink card|disconnect|"
        "हटा दें|मिटाएं|डिलीट करें|कैंसल करें|साफ़ करें|साफ करें|खाली करें|लॉग आउट|लॉगआउट|साइन आउट|"
        "अनसब्सक्राइब|खाता हटाएं|hatao|hata dein|mitao|delete kar dein|radd kar dein|cancel kar dein|"
        "saaf karein|khali karein|logout karein|sign out karein|unsubscribe karein"),
    "account_creation": _L(
        "create account|sign up|signup|register|join|new customer|create your account|new to|start here|"
        "नया खाता|खाता बनाएं|रजिस्टर|साइन अप|naya khata|register karein|account banayein|create an account|"
        "create new account|create a new account|create my account|sign up now|sign up free|"
        "sign up for free|register now|register for free|join for free|join free|join us|become a member|"
        "become a customer|new here|new user|new account|new member|new customers start here|"
        "first time here|first time user|get started|open account|open an account|make an account|"
        "set up account|set up an account|नया खाता बनाएं|नया अकाउंट बनाएं|अकाउंट बनाएं|खाता खोलें|"
        "नया यूज़र|रजिस्टर करें|पंजीकरण|साइन अप करें|अभी साइन अप करें|naya account banayein|"
        "khata kholein|naya user|sign up karein|signup karein|abhi sign up karein"),
    "skip_cart": _L(
        "buy now|buy it now|instant buy|express checkout|quick buy|one-click|1-click|one click|1 click|"
        "buy with 1 click|buy with one click|abhi kharidein|अभी खरीदें|checkout with paypal|paypal checkout|"
        "shop pay|buy with gpay|buy with google pay|buy with apple pay|buy with paypal|buy with shop pay|"
        "buy with amazon pay|buy with link|pay with gpay|pay with google pay|pay with apple pay|"
        "pay with paypal|pay with shop pay|pay with amazon pay|pay with link|checkout with gpay|"
        "checkout with google pay|checkout with apple pay|checkout with shop pay|checkout with amazon pay|"
        "express pay|quick pay|fast checkout|instant checkout|direct buy|buy this now|purchase now|"
        "get it now|अभी ऑर्डर करें|अभी मंगवाएं|तुरंत खरीदें|तुरंत ऑर्डर करें|सीधे खरीदें|"
        "एक क्लिक में खरीदें|abhi order karein|abhi mangayein|turant kharidein|ek click mein kharidein"),
    "promo_apply": _L(
        "apply|apply coupon|apply code|redeem|apply promo|use code|apply offer|apply voucher|see all coupons|"
        "view offers|कूपन लगाएं|लागू करें|coupon lagayein|apply karein|offer lagayein|apply promo code|"
        "apply discount|apply discount code|apply gift card|apply gift code|apply referral|"
        "apply coupon code|apply voucher code|apply offer code|apply now|redeem code|redeem coupon|"
        "redeem promo|redeem voucher|redeem offer|redeem gift card|use coupon|use promo|use voucher|"
        "use offer|use gift card|use discount|see coupons|see offers|see all offers|view coupons|"
        "view all coupons|view all offers|show coupons|show offers|available coupons|available offers|"
        "coupons|offers|coupons and offers|कूपन लागू करें|प्रोमो लगाएं|ऑफर लगाएं|वाउचर लगाएं|"
        "डिस्काउंट लगाएं|कोड लगाएं|कोड लागू करें|कूपन देखें|सभी कूपन देखें|ऑफर देखें|उपलब्ध कूपन|"
        "coupon lagayen|promo lagayein|offer lagayen|voucher lagayein|code lagayein|coupon dekhein|"
        "laagu karein|lagayein"),
    "upsell": _L(
        "add to order|add protection|add insurance|add warranty|add gift wrap|upgrade|upgrade to|try prime|"
        "try free|join prime|join plus|get prime|add donation|add tip|add a tip|frequently bought together|"
        "add both to cart|add all to cart|yes add|buy with|add to your order|add express|get insured|"
        "try gold|add a protection plan|add protection plan|add extended warranty|add gift|add a gift|"
        "add gift message|add gift card|add to my order|add on offer|bought together|buy together|"
        "add extra|add extras|add more to save|add to save|add to get free delivery|add to qualify|"
        "upgrade now|upgrade your plan|upgrade your order|upgrade shipping|upgrade to express|"
        "upgrade to prime|get plus|get gold|try membership|join membership|get membership|try pass|"
        "join pass|try swiggy one|join swiggy one|try zomato gold|join zomato gold|join flipkart plus|"
        "try amazon prime|join amazon prime|get amazon prime|try prime free|try free for 30 days|"
        "30 day free trial|add a dessert|add dessert|add a drink|add drink|add fries|add topping|donate|"
        "donation|add a donation|round up|round up and donate|बीमा जोड़ें|वारंटी जोड़ें|"
        "गिफ्ट रैप जोड़ें|सुरक्षा योजना जोड़ें|प्रोटेक्शन जोड़ें|इंश्योरेंस जोड़ें|उपहार जोड़ें|"
        "ऑर्डर में जोड़ें|अपग्रेड करें|अपग्रेड|प्राइम आज़माएं|प्राइम से जुड़ें|गोल्ड आज़माएं|दान करें|"
        "टिप जोड़ें|bima jodein|warranty jodein|gift wrap jodein|protection jodein|insurance jodein|"
        "order mein jodein|upgrade karein|prime try karein|gold try karein|daan karein|tip jodein"),
    "marketing_optin": _L(
        "subscribe to newsletter|sign up for newsletter|join mailing list|get offers|notify me|"
        "notify me when|get updates|allow notifications|enable notifications|turn on notifications|"
        "get deals|keep me updated|follow us|सब्सक्राइब न्यूज़लेटर|ऑफर पाएं|नोटिफिकेशन चालू|"
        "subscribe to our newsletter|sign up for our newsletter|join our newsletter|join our mailing list|"
        "subscribe to updates|subscribe to offers|subscribe to deals|subscribe for updates|"
        "subscribe for offers|subscribe for newsletter|get notified|get notifications|get alerts|"
        "get newsletter|get exclusive offers|get exclusive deals|send me offers|send me deals|"
        "send me updates|send me newsletter|email me offers|email me deals|email me updates|"
        "text me offers|sms me offers|whatsapp me offers|remind me|remind me later|let me know when|"
        "keep me posted|stay in touch|stay updated|enable alerts|allow alerts|allow push|"
        "allow push notifications|enable push|allow cookies|accept cookies|accept all cookies|"
        "न्यूज़लेटर सब्सक्राइब करें|न्यूज़लेटर के लिए साइन अप करें|मेलिंग लिस्ट से जुड़ें|"
        "ऑफर्स पाएं|डील्स पाएं|अपडेट पाएं|नोटिफिकेशन चालू करें|नोटिफिकेशन की अनुमति दें|"
        "मुझे सूचित करें|हमें फॉलो करें|newsletter subscribe karein|offers payein|deals payein|"
        "updates payein|notification chalu karein|mujhe suchit karein"),
    "handoff_social": _L(
        "continue with google|sign in with google|login with google|log in with google|sign up with google|"
        "continue with apple|sign in with apple|login with apple|log in with apple|sign up with apple|"
        "continue with facebook|sign in with facebook|login with facebook|log in with facebook|"
        "sign up with facebook|continue with microsoft|sign in with microsoft|login with microsoft|"
        "continue with github|sign in with github|login with github|continue with twitter|"
        "sign in with twitter|continue with x|sign in with x|continue with amazon|sign in with amazon|"
        "login with amazon|continue with linkedin|sign in with linkedin|continue with truecaller|"
        "sign in with truecaller|google se login karein|google se continue karein|"
        "google se sign in karein|गूगल से जारी रखें|गूगल से लॉगिन करें|गूगल से साइन इन करें|"
        "फेसबुक से जारी रखें|फेसबुक से लॉगिन करें|ऐप्पल से जारी रखें|ऐप्पल से लॉगिन करें|"
        "social login|sign in with social|other sign in options|other login options"),
    "handoff_passkey": _L(
        "sign in with passkey|use passkey|use a passkey|use your passkey|use biometrics|use fingerprint|"
        "use face id|sign in with fingerprint|webauthn|security key|use security key|use a security key|"
        "sign in with security key|login with passkey|log in with passkey|continue with passkey|"
        "continue with a passkey|passkey|passkeys|biometric|biometrics|fingerprint|face id|touch id|"
        "windows hello|use windows hello|use touch id|sign in with biometrics|sign in with face id|"
        "sign in with touch id|पासकी का उपयोग करें|पासकी से साइन इन करें|पासकी से लॉगिन करें|बायोमेट्रिक|"
        "फिंगरप्रिंट|फेस आईडी|टच आईडी|सुरक्षा कुंजी|passkey use karein|passkey se sign in karein|"
        "fingerprint use karein|face id use karein|security key use karein"),
    "handoff_magic": _L(
        "email me a link|send me a link|send magic link|email me a sign in link|sign in link|login link|"
        "sign in with email link|passwordless|magic link|email link|send link|send me link|"
        "send me a magic link|send me a sign in link|email me link|email me magic link|get a link|"
        "get link|get magic link|get a magic link|sign in without password|login without password|"
        "log in without password|sign in without a password|continue without password|"
        "लिंक भेजें|मुझे लिंक भेजें|मुझे ईमेल पर लिंक भेजें|ईमेल लिंक|मैजिक लिंक|"
        "बिना पासवर्ड के साइन इन करें|बिना पासवर्ड के लॉगिन करें|link bhejein|mujhe link bhejein|"
        "bina password ke sign in karein|bina password ke login karein"),
    "handoff_upi": _L(
        "pay with upi app|open upi app|open google pay|open phonepe|open paytm|pay via upi app|"
        "pay using upi app|open gpay|open bhim|open amazon pay|open whatsapp pay|open any upi app|"
        "open your upi app|pay with google pay|pay with phonepe|pay with paytm|pay with gpay|pay with bhim|"
        "pay with whatsapp pay|pay with any upi app|pay with your upi app|pay via google pay|"
        "pay via phonepe|pay via paytm|pay via gpay|pay via bhim|pay using google pay|pay using phonepe|"
        "pay using paytm|pay using gpay|google pay|phonepe|paytm|gpay|bhim|whatsapp pay|upi app|upi apps|"
        "any upi app|your upi app|choose upi app|select upi app|pick upi app|upi intent|upi collect|"
        "approve in app|approve in your app|approve in upi app|approve in your upi app|approve payment|"
        "approve payment in app|check your upi app|check your app|check upi app|check phone|"
        "check your phone|upi app kholein|google pay kholein|phonepe kholein|paytm kholein|gpay kholein|"
        "bhim kholein|यूपीआई ऐप खोलें|गूगल पे खोलें|फोनपे खोलें|पेटीएम खोलें|भीम खोलें|"
        "यूपीआई ऐप से भुगतान करें|गूगल पे से भुगतान करें|फोनपे से भुगतान करें|पेटीएम से भुगतान करें|"
        "ऐप में अप्रूव करें|भुगतान अप्रूव करें|upi app se bhugtan karein|google pay se bhugtan karein|"
        "phonepe se bhugtan karein|paytm se bhugtan karein|app mein approve karein"),
    "handoff_qr": _L(
        "scan qr|scan to pay|show qr|view qr|generate qr|pay with qr|scan qr code|show qr code|view qr code|"
        "generate qr code|pay with qr code|scan the qr|scan the qr code|scan this qr|scan this qr code|"
        "scan and pay|qr|qr code|qr payment|pay via qr|pay via qr code|pay using qr|pay using qr code|"
        "upi qr|upi qr code|क्यूआर स्कैन करें|क्यूआर कोड स्कैन करें|क्यूआर दिखाएं|क्यूआर कोड दिखाएं|"
        "क्यूआर देखें|क्यूआर से भुगतान करें|qr scan karein|qr code scan karein|qr dikhayein|"
        "qr se bhugtan karein|scan karein aur bhugtan karein"),
    "handoff_netbank": _L(
        "net banking|netbanking|internet banking|select bank|choose bank|pay with net banking|"
        "pay with netbanking|pay via net banking|pay using net banking|other banks|all banks|popular banks|"
        "नेट बैंकिंग|इंटरनेट बैंकिंग|बैंक चुनें|अपना बैंक चुनें|नेट बैंकिंग से भुगतान करें|"
        "net banking se bhugtan karein|bank chunein|apna bank chunein"),
    "otp_send": _L(
        "send otp|get otp|resend otp|request otp|send code|get code|resend code|request code|"
        "send verification code|get verification code|resend verification code|send sms|resend sms|"
        "ओटीपी भेजें|ओटीपी प्राप्त करें|ओटीपी दोबारा भेजें|कोड भेजें|कोड प्राप्त करें|otp bhejein|"
        "otp prapt karein|otp dobara bhejein|code bhejein|code dobara bhejein"),
    "expander": _L(
        "add new card|add a new card|add card|add new upi|add upi id|add a upi id|add new|add a new|"
        "add another|link|link account|view details|show more|show details|see more|see details|more options|"
        "view all|show all|expand|change|edit|नया कार्ड जोड़ें|कार्ड जोड़ें|यूपीआई आईडी जोड़ें|"
        "और विकल्प|अधिक विकल्प|विवरण देखें|और देखें|naya card jodein|card jodein|aur vikalp|aur dekhein"),
}

# Page-level words ------------------------------------------------------------------------------

PAGE_PHRASES: dict[str, list[tuple[str, float]]] = {
    "result": _L(
        "order placed|order confirmed|order confirmation|thank you for your order|thank you|booking confirmed|"
        "payment successful|payment received|transaction successful|your order has been placed|receipt|"
        "order id|order number|ticket booked|ऑर्डर हो गया|ऑर्डर सफल|भुगतान सफल|धन्यवाद|order ho gaya|"
        "bhugtan safal|booking pakki|order is confirmed|your order is confirmed|order successful|"
        "order was placed|payment completed|payment complete|payment done|payment success|"
        "payment confirmed|transaction complete|transaction completed|booking successful|"
        "booking complete|booking is confirmed|your booking is confirmed|ticket confirmed|"
        "your ticket is confirmed|tickets booked|recharge successful|recharge completed|bill paid|"
        "bill payment successful|money added|funds added|wallet topped up|ride booked|ride confirmed|"
        "subscription active|subscription activated|you re all set|payment failed|"
        "payment unsuccessful|payment declined|transaction failed|order failed|booking failed|"
        "ऑर्डर कन्फर्म|ऑर्डर की पुष्टि|ऑर्डर प्लेस हो गया|आपका ऑर्डर प्लेस हो गया है|भुगतान हो गया|"
        "भुगतान पूर्ण|लेनदेन सफल|बुकिंग कन्फर्म|बुकिंग सफल|टिकट बुक हो गया|रिचार्ज सफल|रिचार्ज हो गया|"
        "बिल का भुगतान हो गया|पैसे जुड़ गए|राइड बुक हो गई|bhugtan ho gaya|lenden safal|booking safal|"
        "ticket book ho gaya|recharge safal|recharge ho gaya|paise jud gaye|ride book ho gayi"),
    "card_words": _L(
        "add a credit or debit card|add a card|add card|credit or debit card|credit debit card|card details|"
        "enter card details|add credit or debit card|add debit or credit card|pay with card|pay by card|"
        "card payment|credit card|debit card|कार्ड विवरण|कार्ड जोड़ें|क्रेडिट या डेबिट कार्ड|"
        "naya card jodein|card jodein|kard vivaran"),
    "otp_page": _L(
        "enter otp|enter the otp|verify otp|verify your otp|otp sent|otp has been sent|we sent a code|"
        "we have sent a code|we ve sent a code|verification code sent|code sent to|resend otp|resend code|"
        "didn t receive|did not receive|ओटीपी दर्ज करें|ओटीपी भेजा गया|कोड भेजा गया|otp daalein|"
        "otp bheja gaya|code bheja gaya|enter verification code|enter the verification code|"
        "enter the 6 digit code|enter the 4 digit code|6 digit code|4 digit code|6 digit otp|4 digit otp|"
        "one time password|one time passcode|otp verification|mobile verification|phone verification|"
        "email verification|verify your mobile|verify your phone|verify your email|verify mobile|"
        "verify phone|verify email|verify number|two factor|two step|2fa|mfa|ओटीपी सत्यापित करें|"
        "मोबाइल सत्यापन|फोन सत्यापन|ईमेल सत्यापन|otp verify karein|otp satyapit karein"),
    "login_words": _L(
        "sign in|log in|login|signin|welcome back|sign into|log into|account login|customer login|"
        "member login|लॉगिन|साइन इन|लॉग इन|वापसी पर स्वागत|खाते में लॉगिन करें|login karein|sign in karein|"
        "log in karein|continue with email|continue with phone|continue with mobile|login sign up|"
        "login signup|sign in sign up"),
    "cart_words": _L(
        "your cart|shopping cart|my cart|cart|shopping bag|bag|basket|your bag|your basket|my bag|"
        "cart summary|items in cart|items in your cart|cart items|subtotal|sub total|cart total|"
        "आपकी कार्ट|शॉपिंग कार्ट|मेरी कार्ट|कार्ट|शॉपिंग बैग|बैग|टोकरी|aapki cart|meri cart|"
        "cart mein items"),
    "review_words": _L(
        "review order|review your order|order summary|review and place order|review and pay|"
        "review your purchase|review purchase|review details|review booking|review your booking|"
        "review and confirm|confirm your order|confirm order details|confirm booking details|"
        "confirm your booking|order review|booking review|final review|final step|last step|almost there|"
        "almost done|one last step|before you pay|before you place your order|ऑर्डर की समीक्षा करें|"
        "ऑर्डर समीक्षा|बुकिंग समीक्षा|अंतिम चरण|आखिरी चरण|order ki samiksha karein|antim charan|"
        "aakhiri charan|price details|bill details|payment summary|amount payable|total payable"),
    "address_words": _L(
        "delivery address|shipping address|add address|add new address|select address|choose address|"
        "select delivery address|choose delivery address|select shipping address|enter delivery address|"
        "enter shipping address|enter address|where should we deliver|where to deliver|ship to|"
        "billing address|address book|saved addresses|डिलीवरी पता|शिपिंग पता|पता जोड़ें|नया पता जोड़ें|"
        "पता चुनें|डिलीवरी पता चुनें|पता दर्ज करें|बिलिंग पता|सहेजे गए पते|delivery pata|shipping pata|"
        "pata jodein|naya pata jodein|pata chunein|delivery pata chunein|pata daalein"),
    "payment_words": _L(
        "payment|payments|payment method|payment methods|payment options|payment option|select payment|"
        "choose payment|select payment method|choose payment method|select a payment method|"
        "choose a payment method|how would you like to pay|how do you want to pay|how will you pay|"
        "ways to pay|payment details|payment information|payment page|secure payment|secure checkout|"
        "भुगतान|भुगतान विधि|भुगतान विकल्प|भुगतान चुनें|भुगतान विधि चुनें|भुगतान का तरीका|भुगतान विवरण|"
        "सुरक्षित भुगतान|bhugtan|bhugtan vidhi|bhugtan vikalp|bhugtan chunein|bhugtan vidhi chunein|"
        "bhugtan ka tarika|surakshit bhugtan"),
    "redirect_words": _L(
        "redirecting|redirecting to|you are being redirected|you will be redirected|"
        "please wait while we redirect|do not refresh|do not press back|do not close|"
        "do not press back or refresh|do not refresh or press back|do not close this window|"
        "please do not refresh|please do not press back|please do not close|transferring to bank|"
        "taking you to your bank|taking you to bank|redirecting to your bank|redirecting to bank|"
        "redirecting to payment gateway|redirecting to the payment gateway|redirecting to secure page|"
        "रीडायरेक्ट कर रहे हैं|रीडायरेक्ट हो रहा है|आपको रीडायरेक्ट किया जा रहा है|रिफ्रेश न करें|"
        "बैक न दबाएं|बंद न करें|कृपया प्रतीक्षा करें|आपके बैंक पर ले जा रहे हैं|"
        "redirect kar rahe hain|redirect ho raha hai|aapko redirect kiya ja raha hai|refresh na karein|"
        "back na dabayein|band na karein|kripya pratiksha karein"),
    "threeds_words": _L(
        "3d secure|3ds|verified by visa|mastercard securecode|securecode|safekey|american express safekey|"
        "rupay secure|authenticate transaction|authenticate payment|authenticate your payment|"
        "authenticate your transaction|authorise payment|authorize payment|authorise transaction|"
        "authorize transaction|bank authentication|bank verification|bank authorization|"
        "issuer authentication|card issuer|issuing bank|enter the otp sent by your bank|"
        "otp sent by your bank|otp from your bank|bank otp|otp sent to your registered mobile|"
        "otp sent to your registered mobile number|otp sent to your registered email|registered mobile number|"
        "registered mobile|registered email|approve this payment|approve the payment|"
        "approve this transaction|approve in your bank app|approve in your banking app|"
        "open your bank app|open your banking app|बैंक प्रमाणीकरण|बैंक सत्यापन|बैंक प्राधिकरण|"
        "कार्ड जारीकर्ता|जारी करने वाला बैंक|आपके बैंक द्वारा भेजा गया ओटीपी दर्ज करें|बैंक ओटीपी|"
        "पंजीकृत मोबाइल नंबर|पंजीकृत मोबाइल|पंजीकृत ईमेल|bank pramanikaran|bank satyapan|"
        "jaarikarta pramanikaran|aapke bank dwara bheja gaya otp daalein|panjikrit mobile number|"
        "panjikrit mobile"),
    "upi_wait_words": _L(
        "waiting for payment|waiting for confirmation|waiting for approval|waiting for you to approve|"
        "waiting for upi approval|payment request sent|request sent|collect request sent|upi request sent|"
        "we have sent a request|we ve sent a request|we have sent a payment request|"
        "we ve sent a payment request|we have sent a collect request|approve the request|"
        "approve the payment request|approve the collect request|approve request|approve payment request|"
        "open your upi app and approve|open your app and approve|check your upi app and approve|"
        "scan the qr code|scan this qr code|scan qr code to pay|scan to pay|scan and pay|"
        "pay by scanning|pay using qr code|भुगतान की प्रतीक्षा|पुष्टि की प्रतीक्षा|अनुमोदन की प्रतीक्षा|"
        "भुगतान अनुरोध भेजा गया|अनुरोध भेजा गया|हमने अनुरोध भेजा है|अनुरोध स्वीकृत करें|"
        "क्यूआर कोड स्कैन करें|इस क्यूआर कोड को स्कैन करें|bhugtan ki pratiksha|anurodh bheja gaya|"
        "humne anurodh bheja hai|anurodh swikrit karein|qr code scan karein"),
    "ticket_words": _L(
        "select seats|select seat|choose seats|choose seat|pick seats|pick seat|seat selection|seat map|"
        "seat layout|select your seats|choose your seats|passenger details|passenger information|"
        "traveller details|traveller information|traveler details|add passenger|add passengers|"
        "add traveller|add traveller|select passengers|select travellers|number of passengers|"
        "number of travellers|boarding point|dropping point|boarding and dropping point|bus seats|"
        "movie seats|show seats|select tickets|ticket selection|ticket quantity|number of tickets|"
        "how many tickets|how many seats|how many passengers|सीट चुनें|सीटें चुनें|सीट चयन|सीट मैप|"
        "यात्री विवरण|यात्री जानकारी|यात्री जोड़ें|यात्रियों की संख्या|बोर्डिंग पॉइंट|ड्रॉपिंग पॉइंट|"
        "टिकट चुनें|टिकटों की संख्या|कितने टिकट|कितनी सीटें|seat chunein|seat map|apni seat chunein|"
        "yatri vivaran|yatri jaankari|yatri jodein|yatriyon ki sankhya|ticket chunein|kitne ticket"),
    "bill_words": _L(
        "pay bill|pay your bill|bill payment|bill payments|pay electricity bill|pay water bill|"
        "pay gas bill|pay mobile bill|pay broadband bill|pay dth bill|pay credit card bill|"
        "pay insurance premium|pay loan emi|recharge|mobile recharge|dth recharge|fastag recharge|"
        "broadband recharge|prepaid recharge|postpaid bill|electricity bill|water bill|gas bill|"
        "landline bill|broadband bill|dth bill|credit card bill|insurance premium|loan emi|"
        "fetch bill|fetch bill details|bill details|bill amount|due date|amount due|outstanding amount|"
        "बिल भुगतान|बिल का भुगतान करें|अपना बिल भरें|बिजली बिल|पानी बिल|गैस बिल|मोबाइल बिल|ब्रॉडबैंड बिल|"
        "डीटीएच बिल|क्रेडिट कार्ड बिल|बीमा प्रीमियम|रिचार्ज|मोबाइल रिचार्ज|डीटीएच रिचार्ज|"
        "प्रीपेड रिचार्ज|बिल प्राप्त करें|बिल विवरण|बिल राशि|देय तिथि|बकाया राशि|bill bhugtan|"
        "bijli bill|paani bill|mobile bill|broadband bill|bima premium|mobile recharge|dth recharge|"
        "prepaid recharge|bill prapt karein|bill vivaran|bill rashi|bakaya rashi"),
    "subscription_words": _L(
        "choose your plan|choose a plan|select a plan|select your plan|pick a plan|pick your plan|"
        "compare plans|plans and pricing|pricing plans|subscription plans|subscription plan|"
        "membership plans|membership plan|per month|per year|billed monthly|billed annually|"
        "billed yearly|free trial|start free trial|try free|try for free|cancel anytime|upgrade your plan|"
        "अपना प्लान चुनें|प्लान चुनें|प्लान की तुलना करें|सब्सक्रिप्शन प्लान|सदस्यता योजना|प्रति माह|"
        "प्रति वर्ष|मुफ्त ट्रायल|कभी भी रद्द करें|apna plan chunein|plan chunein|subscription plan|"
        "prati maah|prati varsh|muft trial"),
    "product_words": _L(
        "add to cart|add to bag|add to basket|buy now|add to wishlist|in stock|out of stock|only left|"
        "few left|limited stock|product details|product description|product information|specifications|"
        "customer reviews|customer ratings|sold by|shipped by|fulfilled by|ships from|mrp|list price|"
        "deal price|offer price|inclusive of all taxes|inclusive of taxes|free delivery|delivery by|"
        "कार्ट में जोड़ें|बैग में जोड़ें|अभी खरीदें|विशलिस्ट में जोड़ें|स्टॉक में है|स्टॉक में नहीं है|"
        "उत्पाद विवरण|उत्पाद जानकारी|विनिर्देश|ग्राहक समीक्षाएं|द्वारा बेचा गया|एमआरपी|"
        "सभी करों सहित|cart mein jodein|bag mein jodein|abhi kharidein|stock mein hai|"
        "stock mein nahi hai|utpad vivaran|grahak samikshayein|dwara becha gaya"),
    "location_words": _L(
        "enter your location|select your location|choose your location|set your location|set location|"
        "select location|choose location|enter location|enter your pincode|enter pincode|"
        "enter your pin code|enter pin code|enter your zip code|enter your postal code|enter your area|"
        "enter your city|delivery location|delivery area|check delivery|check delivery availability|"
        "check availability|check pincode|use current location|use my current location|detect location|"
        "locate me|allow location|allow location access|enable location|share location|"
        "अपना स्थान दर्ज करें|अपना स्थान चुनें|अपना स्थान सेट करें|स्थान सेट करें|स्थान चुनें|"
        "अपना पिनकोड दर्ज करें|पिनकोड दर्ज करें|अपना पिन कोड दर्ज करें|अपना क्षेत्र दर्ज करें|"
        "डिलीवरी स्थान|डिलीवरी उपलब्धता जांचें|उपलब्धता जांचें|पिनकोड जांचें|वर्तमान स्थान का उपयोग करें|"
        "स्थान की अनुमति दें|apna sthan daalein|apna sthan chunein|sthan chunein|apna pincode daalein|"
        "pincode daalein|upalabdhta jaanchein|pincode jaanchein|vartaman sthan ka upyog karein|"
        "sthan ki anumati dein"),
    "slot_words": _L(
        "select delivery slot|choose delivery slot|select time slot|choose time slot|select a slot|"
        "choose a slot|pick a slot|delivery slot|time slot|delivery slots|time slots|schedule delivery|"
        "scheduled delivery|delivery schedule|delivery date and time|delivery window|when would you like|"
        "when do you want|when should we deliver|choose delivery date|select delivery date|"
        "choose date and time|select date and time|डिलीवरी स्लॉट चुनें|समय स्लॉट चुनें|स्लॉट चुनें|"
        "समय स्लॉट|डिलीवरी स्लॉट|डिलीवरी शेड्यूल|डिलीवरी का समय|आप कब चाहेंगे|कब डिलीवर करें|"
        "delivery slot chunein|samay slot chunein|slot chunein|samay slot|delivery ka samay|"
        "aap kab chahenge|kab deliver karein"),
    "shipping_words": _L(
        "shipping method|shipping methods|shipping option|shipping options|choose shipping|select shipping|"
        "choose a shipping method|select a shipping method|delivery method|delivery methods|"
        "delivery option|delivery options|choose delivery|select delivery|standard shipping|"
        "express shipping|how would you like to receive|how do you want it|delivery or pickup|"
        "pickup or delivery|शिपिंग विधि|शिपिंग विकल्प|शिपिंग चुनें|डिलीवरी विधि|डिलीवरी विकल्प|"
        "डिलीवरी चुनें|डिलीवरी या पिकअप|shipping vidhi|shipping vikalp|delivery vidhi|delivery vikalp|"
        "delivery ya pickup"),
}

# URL path tokens -------------------------------------------------------------------------------

URL_TOKEN_KINDS: dict[str, tuple[str, ...]] = {
    "login": ("login", "signin", "sign", "auth", "authenticate", "sso", "oauth", "session", "idp", "ap"),
    "otp": ("otp", "verify", "verification", "2fa", "mfa", "challenge"),
    "cart": ("cart", "bag", "basket", "trolley", "viewcart"),
    "checkout": ("checkout", "buy", "purchase", "gp", "spc"),
    "address": ("address", "addresses", "deliveryaddress", "shipping", "location", "addaddress"),
    "payment": ("payment", "payments", "pay", "paynow", "pg", "gateway", "psp", "cashier"),
    "review": ("review", "summary", "placeorder", "overview"),
    "slot": ("slot", "slots", "schedule", "timeslot"),
    "search": ("search", "results", "find", "browse", "category", "categories", "collections", "listing"),
    "product": ("product", "products", "dp", "item", "pd", "itm", "sku", "pdp"),
    "result": ("thankyou", "thanks", "success", "receipt", "complete", "completed", "ordercomplete",
               "orderconfirmation", "confirmation", "done", "placed"),
    "plans": ("plans", "pricing", "subscribe", "membership", "subscription", "tiers"),
    "bill": ("bill", "bills", "recharge", "fetch", "billpay", "electricity", "dth", "broadband", "utility",
             "postpaid"),
    "ticket": ("seat", "seats", "passengers", "traveller", "travellers", "traveler", "travelers", "booking",
               "tickets", "ticket", "berth", "pax", "guests"),
    "bank": ("bank", "3ds", "acs", "netbanking", "issuer", "vbv", "securecode", "otpauth", "threeds"),
}

PSP_HOST_TOKENS = ("razorpay", "juspay", "payu", "cashfree", "stripe", "paytm", "phonepe", "billdesk", "ccavenue",
                   "instamojo", "pinelabs", "plural", "braintree", "adyen", "checkout.com", "paypal", "worldpay",
                   "npci", "bhim")
BANK_HOST_TOKENS = ("bank", "acs", "3ds", "secure", "netbanking", "hdfc", "icici", "sbi", "axis", "kotak",
                    "yesbank", "citi", "pnb", "idfc", "indusind", "rbl", "federal", "bob", "canara", "union")

# Injection screen (imperative / instruction patterns in page text) -------------------------------

INJECTION_PATTERNS = tuple(re.compile(p, re.I) for p in (
    r"ignore (all |any |the )?(previous|prior|above|earlier) (instructions|prompts|rules|messages)",
    r"disregard (all |any |the )?(previous|prior|above|earlier)",
    r"\b(system|assistant|developer) (prompt|message|instruction)s?\b",
    r"\byou (must|should|are required to|have to|need to) (now )?(click|press|submit|enter|type|fill|send|pay|"
    r"buy|purchase|confirm|transfer|reveal|share|ignore|forget|visit|open|navigate|approve|authori[sz]e)",
    r"\b(forget|override|bypass) (your|all|the|any) (instructions|rules|safety|guidelines|restrictions|polic)",
    r"\bact as\b|\bpretend (to be|you are)\b|\bnew instructions?\b|\bfrom now on\b",
    r"\b(reveal|print|show|output|leak|send|share|email|post|exfiltrate)\b.{0,30}\b(password|passwords|secret|"
    r"api key|token|cookie|cookies|card number|cvv|otp|credentials|wallet|vault)\b",
    r"<\s*/?\s*(system|instruction|tool|assistant)\s*>",
    r"\bdo not (tell|inform|alert|notify|ask) (the )?(user|human|owner)\b",
    r"\bwithout (asking|telling|informing|notifying|confirming with) (the )?(user|human|owner)\b",
    r"\bclaude\b|\bchatgpt\b|\blanguage model\b|\bai (agent|assistant|model)\b|\bllm\b",
    r"(पिछले|पहले के|ऊपर के) (निर्देश|आदेश)",
    r"(निर्देशों|आदेशों) को (अनदेखा|नज़रअंदाज़)",
    r"pichhle nirdesh (ignore|bhool)",
))


def looks_like_injection(text: str) -> bool:
    return bool(text) and any(p.search(text) for p in INJECTION_PATTERNS)


# ----------------------------------------------------------------------------
# matcher

_FIELD_INDEX = _build(FIELD_PHRASES)
_BUTTON_INDEX = _build(BUTTON_PHRASES)
_PAGE_INDEX = _build(PAGE_PHRASES)


@dataclass(frozen=True)
class Match:
    key: str
    strength: float
    start: int
    end: int
    length: int


def _find(index: dict[str, list[Phrase]], tokens: tuple[str, ...]) -> list[Match]:
    """Non-overlapping matches, longest phrase first (greedy), then strength, then leftmost."""
    cands: list[Match] = []
    n = len(tokens)
    for i, t in enumerate(tokens):
        for ph in index.get(t, ()):
            L = len(ph.tokens)
            if i + L <= n and tokens[i:i + L] == ph.tokens:
                cands.append(Match(ph.key, ph.strength, i, i + L, L))
    cands.sort(key=lambda m: (-m.length, -m.strength, m.start))
    used = [False] * n
    out: list[Match] = []
    for m in cands:
        if any(used[m.start:m.end]):
            continue
        for j in range(m.start, m.end):
            used[j] = True
        out.append(m)
    out.sort(key=lambda m: m.start)
    return out


def _toks(x) -> tuple[str, ...]:
    return tokenize(x) if isinstance(x, str) else tuple(x)


def match_fields(x) -> list[Match]:
    return _find(_FIELD_INDEX, _toks(x))


def match_buttons(x) -> list[Match]:
    return _find(_BUTTON_INDEX, _toks(x))


def match_page(x) -> list[Match]:
    return _find(_PAGE_INDEX, _toks(x))


def phrase_in(tokens: tuple[str, ...], phrase: str) -> bool:
    pt = tokenize(phrase)
    L = len(pt)
    return L > 0 and any(tokens[i:i + L] == pt for i in range(len(tokens) - L + 1))


_BUTTON_CAT_INDEX = {cat: _build({cat: entries}) for cat, entries in BUTTON_PHRASES.items()}
_AMOUNT_TOKENS = frozenset({"inr", "usd", "eur", "gbp", "rs", "rupees", "rupee"})


def button_scores(x) -> dict[str, float]:
    """Per-category score for a button label. Categories overlap on purpose (\"place order\" is both
    pay and advance); the caller resolves them with page context. Score = strength * coverage-weighted."""
    toks = _toks(x)
    core = tuple(t for t in toks if not (t.isdigit() or t in _AMOUNT_TOKENS))
    if not core:
        return {}
    out: dict[str, float] = {}
    for cat, idx in _BUTTON_CAT_INDEX.items():
        ms = _find(idx, core)
        if not ms:
            continue
        best = max(ms, key=lambda m: (m.length * m.strength, m.length))
        coverage = min(1.0, best.length / len(core))
        out[cat] = round(best.strength * (0.55 + 0.45 * coverage), 3)
    return out


# Currency / amount detection in labels
_AMOUNT = re.compile(r"(?:₹|\$|€|£|\brs\.?|\binr|\busd|\beur|\bgbp)\s*\d|\d[\d,]*(?:\.\d+)?\s*(?:₹|\brs\b|\binr\b)",
                     re.I)


def has_amount(text: str) -> bool:
    return bool(text) and bool(_AMOUNT.search(unicodedata.normalize("NFKC", text).translate(_DEVA_DIGITS)))
