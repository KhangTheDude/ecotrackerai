import random
import os
import re
import json
import base64
import httpx
from PIL import Image
from django.conf import settings

ALLOWED_AI_CATEGORIES = [
    "recycling",
    "tree_planting",
    "green_transport",
    "clean_up",
    "saving_energy",
    "reusable_item",
]


def _normalize_text(value):
    if not value:
        return ""
    return re.sub(r"[^a-z0-9\u00C0-\u024F\u1E00-\u1EFF]+", " ", value.lower()).strip()


def _contains_any(text, needles):
    return any(needle in text for needle in needles)


def moderate_upload_content(image_file, caption=""):
    """
    Runs a lightweight local moderation pass before the action is approved.
    Content is rejected when it looks spammy, inappropriate, or unrelated to nature-saving.
    """
    filename = getattr(image_file, "name", "") or ""
    caption_text = _normalize_text(caption)
    file_text = _normalize_text(filename)
    combined_text = f"{caption_text} {file_text}".strip()

    spam_markers = [
        "buy now", "click here", "limited time", "free money", "guaranteed", "subscribe",
        "follow for", "crypto", "casino", "lottery", "viagra", "xxx", "porn", "nude",
        "spam", "promotion", "sponsor", "discount", "earn money"
    ]
    inappropriate_markers = [
        "violence", "blood", "gore", "kill", "hate", "racist", "nazi", "terror", "self harm",
        "weapon", "murder", "abuse", "drugs", "sexual", "explicit"
    ]
    eco_markers = [
        "recycle", "recycling", "plastic", "paper", "cardboard", "can", "tree", "plant",
        "garden", "forest", "nature", "wildlife", "ocean", "beach", "clean", "trash", "litter",
        "sweep", "solar", "energy", "light", "bike", "bicycle", "walk", "bus", "train",
        "reuse", "bottle", "cup", "mug", "compost", "sustainable", "eco", "green", "environment",
        "save", "water", "conserve", "earth", "leaf", "flower"
    ]

    if _contains_any(combined_text, spam_markers):
        return {
            "is_valid": False,
            "reason": "The upload looks like spam or promotional content rather than a nature-saving action.",
        }

    if _contains_any(combined_text, inappropriate_markers):
        return {
            "is_valid": False,
            "reason": "The upload contains inappropriate content that cannot be approved.",
        }

    image_is_nature_like = False
    try:
        image_file.seek(0)
        image = Image.open(image_file)
        image = image.convert("RGB")
        image = image.resize((32, 32))
        pixels = list(image.getdata())
        green_pixels = sum(1 for r, g, b in pixels if g > r + 20 and g > b + 20)
        if green_pixels / len(pixels) >= 0.2:
            image_is_nature_like = True
    except Exception:
        image_is_nature_like = False
    finally:
        try:
            image_file.seek(0)
        except Exception:
            pass

    if not combined_text and not image_is_nature_like:
        return {
            "is_valid": False,
            "reason": "The upload is missing useful text and does not appear to contain nature-related imagery.",
        }

    if not image_is_nature_like and not _contains_any(combined_text, eco_markers):
        return {
            "is_valid": False,
            "reason": "The image or caption does not clearly relate to saving nature or the environment.",
        }

    return {
        "is_valid": True,
        "reason": "The upload appears to be a relevant, safe nature-saving action.",
    }


def classify_image_with_gemini(image_file, caption=""):
    """
    Calls Google Gemini 2.5 Flash API to analyze the image and caption.
    Returns a dictionary with: category, confidence, reason, is_eco_action.
    """
    # Load API Key from django settings or environment variables
    api_key = getattr(settings, "GEMINI_API_KEY", None) or os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise ValueError("Google Gemini API Key is not configured.")

    # Read image bytes and encode to base64
    image_bytes = image_file.read()
    image_file.seek(0)  # Reset pointer so Django can read it again

    image_b64 = base64.b64encode(image_bytes).decode("utf-8")
    
    # Determine mime type
    mime_type = "image/jpeg"
    file_name = image_file.name.lower()
    if file_name.endswith(".png"):
        mime_type = "image/png"
    elif file_name.endswith(".webp"):
        mime_type = "image/webp"

    # Call Gemini REST API (gemini-2.5-flash)
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={api_key}"
    
    prompt = f"""
    You are an environmental AI assistant for the EcoTracker app.
    Analyze this image and the user's caption: "{caption}".
    
    First decide whether the submission is safe and relevant. Reject it if it is spam, inappropriate,
    or unrelated to saving nature, the environment, or eco-friendly behavior.
    
    Your task is to classify this environmental action into one of the following 6 categories:
    - "recycling" (sorting waste, plastic, paper, metal, cardboard, cans, etc.)
    - "tree_planting" (planting trees, gardening, watering or caring for plants)
    - "green_transport" (walking, cycling, riding bus, train, or low-carbon travel)
    - "clean_up" (picking up trash, litter, sweeping streets, cleaning shared spaces)
    - "saving_energy" (reducing power use, turning off lights/appliances, using solar energy)
    - "reusable_item" (using reusable bags, water bottles, cups, food containers)
    
    Determine if this is a valid eco-friendly action (is_eco_action).
    Provide a short reason (reason) in English explaining why this is classified under that category.
    
    Respond ONLY with a valid JSON object matching this schema:
    {{
        "category": "recycling" | "tree_planting" | "green_transport" | "clean_up" | "saving_energy" | "reusable_item",
        "confidence": 0.0 to 1.0,
        "reason": "explanation in English",
        "is_eco_action": true | false
    }}
    Do not wrap the JSON in markdown blocks. Just return the raw JSON string.
    """

    payload = {
        "contents": [{
            "parts": [
                {"text": prompt},
                {
                    "inlineData": {
                        "mimeType": mime_type,
                        "data": image_b64
                    }
                }
            ]
        }]
    }

    # Perform request
    response = httpx.post(url, json=payload, timeout=30.0)
    response.raise_for_status()

    result = response.json()
    response_text = result["candidates"][0]["content"]["parts"][0]["text"].strip()

    # Clean markdown if Gemini returned it wrapped in ```json ... ```
    if response_text.startswith("```json"):
        response_text = response_text[7:]
    if response_text.endswith("```"):
        response_text = response_text[:-3]
    response_text = response_text.strip()

    # Parse and return
    data = json.loads(response_text)
    is_eco_action = bool(data.get("is_eco_action", True))
    if not is_eco_action:
        reason = data.get("reason", "The upload was rejected by AI moderation because it was not a valid eco-friendly action.")
    else:
        reason = data.get("reason", "Environmental action confirmed by AI.")

    return {
        "category": data.get("category", random.choice(ALLOWED_AI_CATEGORIES)),
        "confidence": float(data.get("confidence", 0.85)),
        "reason": reason,
        "is_eco_action": is_eco_action,
    }


def classify_eco_image(image_file, caption=""):
    """
    Classifies the eco action. Primarily tries Google Gemini API,
    and falls back to a local moderation-aware classifier on failure or if mock mode is on.
    """
    moderation = moderate_upload_content(image_file, caption)
    if not moderation["is_valid"]:
        return {
            "category": "recycling",
            "confidence": 0.98,
            "reason": moderation["reason"],
            "is_eco_action": False,
        }

    use_mock = getattr(settings, "USE_MOCK_AI", True)
    api_key = getattr(settings, "GEMINI_API_KEY", None) or os.environ.get("GEMINI_API_KEY")

    if not use_mock and api_key:
        try:
            return classify_image_with_gemini(image_file, caption)
        except Exception as e:
            print(f"Gemini API Error: {str(e)}. Falling back to local smart classifier...")

    file_name = (getattr(image_file, "name", "") or "").lower()
    text_to_check = (file_name + " " + caption.lower()).strip()

    if any(k in text_to_check for k in ["tree", "plant", "garden", "trồng cây", "hoa", "cây"]):
        category = "tree_planting"
        reason = "The upload indicates tree planting, gardening, or caring for plants."
    elif any(k in text_to_check for k in ["bike", "cycle", "walk", "bus", "train", "transport", "xe đạp", "đi bộ", "xe buýt"]):
        category = "green_transport"
        reason = "The upload indicates eco-friendly transportation that reduces carbon emissions."
    elif any(k in text_to_check for k in ["trash", "clean", "litter", "sweep", "rác", "dọn dẹp", "quét"]):
        category = "clean_up"
        reason = "The upload indicates cleaning up litter or keeping shared spaces clean."
    elif any(k in text_to_check for k in ["light", "energy", "electric", "power", "solar", "tiết kiệm điện", "tắt điện"]):
        category = "saving_energy"
        reason = "The upload suggests saving energy or using cleaner power sources."
    elif any(k in text_to_check for k in ["bag", "bottle", "cup", "mug", "flask", "reusable", "túi vải", "bình nước"]):
        category = "reusable_item"
        reason = "The upload shows reusable items being used to reduce waste."
    elif any(k in text_to_check for k in ["recycle", "plastic", "paper", "cardboard", "can", "tái chế", "chai nhựa"]):
        category = "recycling"
        reason = "The upload reflects recycling or sorting waste in an eco-friendly way."
    else:
        category = random.choice(ALLOWED_AI_CATEGORIES)
        reason = "The upload matched the moderation rules and was classified by the local eco classifier."

    confidence = 0.94 if caption else 0.82

    return {
        "category": category,
        "confidence": confidence,
        "reason": reason,
        "is_eco_action": True,
    }