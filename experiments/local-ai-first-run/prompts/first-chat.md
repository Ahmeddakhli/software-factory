# First local chat — manual prompt

Paste this into the local model chat UI after the model is loaded.

## Test 1 — basic understanding

أجب باللغة العربية. اشرح في خمس نقاط الفرق بين تشغيل نموذج ذكاء اصطناعي محلياً وتشغيله عبر API سحابي. لا تدّعِ أن النموذج يعمل دون إنترنت إلا إذا كان محمّلاً محلياً بالفعل.

## Test 2 — reasoning and arithmetic

A shop sold 12 items on Monday, 9 on Tuesday, and 15 on Wednesday.
1. Give the total.
2. Give the average per day.
3. Explain the calculation briefly.

Expected: total = 36; average = 12.

## Test 3 — structured output

Return valid JSON only, with keys `model_name`, `runs_locally`, and `limitations`. If you do not know the exact model name, say so rather than guessing.

## Evaluation notes

Record whether the answer:
- Follows the requested language and format.
- Gets arithmetic correct.
- Admits uncertainty instead of inventing hardware/model facts.
- Remains responsive without sustained memory pressure.
