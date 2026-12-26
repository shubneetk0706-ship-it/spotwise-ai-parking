

from spotwise import config
from spotwise.llm import _model

print("Testing Gemini connection...")

try:
    model = _model()
    response = model.invoke(
        "Reply with exactly: Spotwise AI is online!"
    )

    print("\nSUCCESS!")
    print(response.content)

except Exception as e:
    print("\nGEMINI ERROR:")
    print(type(e).__name__)
    print(e)
