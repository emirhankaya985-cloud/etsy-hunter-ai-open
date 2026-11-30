import json
from typing import Dict, List

def generate_etsy_listing(keyword: str, niche: str, blank_model: str = "Bella+Canvas 3001") -> Dict:
    """
    Generates a US-optimized Etsy listing including title, 13 compliant tags,
    formatted description, and Midjourney/DALL-E design prompt.
    """
    clean_kw = keyword.strip().title()
    
    # 1. US Etsy SEO Title (<140 characters, front-loaded)
    if "Shirt" not in clean_kw and "Tee" not in clean_kw:
        title_base = f"{clean_kw} Shirt"
    else:
        title_base = clean_kw
        
    title = f"{title_base}, Retro Graphic Tee, Vintage Aesthetic Unisex T-Shirt, Trendy Streetwear Top, Gift for Her and Him"
    if len(title) > 138:
        title = title[:135].rsplit(" ", 1)[0] + "..."

    # 2. Exactly 13 Etsy Tags (Each must be <= 20 characters)
    raw_tag_candidates = [
        title_base.lower()[:20],
        f"{niche.lower()} shirt"[:20],
        "retro graphic tee"[:20],
        "vintage unisex tee"[:20],
        "trendy aesthetic top"[:20],
        "comfort colors tee"[:20] if "Comfort" in blank_model else "soft unisex shirt"[:20],
        "minimalist t-shirt"[:20],
        "streetwear aesthetic"[:20],
        "cozy crewneck gift"[:20] if "Gildan 18000" in blank_model else "everyday casual tee"[:20],
        "gift for bestie"[:20],
        "birthday gift idea"[:20],
        "trendy oversized tee"[:20],
        "graphic apparel"[:20]
    ]
    
    # Ensure distinct tags, exactly 13 tags, each <= 20 chars
    unique_tags = []
    for tag in raw_tag_candidates:
        clean_tag = tag.strip().lower()[:20]
        if clean_tag and clean_tag not in unique_tags:
            unique_tags.append(clean_tag)
            
    fallback_tags = ["cool gift shirt", "retro 70s vibe", "funny graphic tee", "trendy daily wear"]
    for fb in fallback_tags:
        if len(unique_tags) < 13:
            clean_fb = fb[:20]
            if clean_fb not in unique_tags:
                unique_tags.append(clean_fb)
                
    tags = unique_tags[:13]

    # 3. Formatted US Product Description
    description = f"""✨ {title} ✨

Elevate your everyday wardrobe with our ultra-comfortable, vintage-inspired graphic tee. Printed on premium {blank_model} blanks using state-of-the-art Direct-to-Garment (DTG) printing for vibrant, durable colors that never peel or crack.

👕 SIZING & FIT:
- Classic unisex fit: Runs true to standard US sizing.
- For a relaxed, standard look: Select your normal size.
- For an oversized, trendy streetwear aesthetic: Size up 1 to 2 sizes.
- Detailed size chart available in the listing photos.

🧵 FABRIC & QUALITY:
- 100% Airlume combed and ring-spun cotton (heather colors contain light polyester blend for supreme softness).
- Light-to-medium weight fabric, breathable and perfect for year-round layering.
- Pre-shrunk fabric to minimize shrinkage after washing.

🧼 CARE INSTRUCTIONS:
- Machine wash cold, inside-out on gentle cycle with mild detergent and similar colors.
- Tumble dry on low heat or hang-dry for longest lifespan.
- Do not iron directly over the printed graphic; do not dry clean.

📦 PRODUCTION & SHIPPING (USA):
- Proudly printed and shipped from our US print partners.
- Average processing time: 1-3 business days.
- Standard US domestic shipping: 3-5 business days with live tracking.

💌 CUSTOMER HAPPINESS:
We strive for 100% customer satisfaction. If you have any questions or customization requests, send us a message and we will respond within 24 hours!
"""

    # 4. AI Design Generation Prompt (High-Resolution Vector Graphic)
    design_prompt = (
        f"Aesthetic vintage vector t-shirt graphic for '{clean_kw}', {niche} aesthetic, "
        "70s retro color palette (warm mustard yellow, burnt orange, terracotta, sage green, cream), "
        "bold wavy typography, distressed screenprint texture, clean isolated graphics, "
        "flat vector illustration, white/transparent background, no mockups, ready for direct-to-garment 300 DPI apparel print --v 6.0"
    )

    return {
        "title": title,
        "tags": tags,
        "description": description,
        "ai_design_prompt": design_prompt
    }
