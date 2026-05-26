import os
from dotenv import load_dotenv
from google import genai
from google.genai import types

load_dotenv()
api_key = os.getenv("GEMINI_API_KEY")
client = genai.Client(api_key=api_key)

def search_duckduckgo(query: str) -> str:
    print(f"Tool called with query: {query}")
    try:
        from ddgs import DDGS
        with DDGS() as ddgs:
            results = list(ddgs.text(query, max_results=3))
            if not results:
                return "No results found."
            return str(results)
    except Exception as e:
        print(f"Tool error: {e}")
        return f"Search failed: {e}"

chat = client.chats.create(
    model='gemini-2.0-flash-lite',
    config=types.GenerateContentConfig(
        system_instruction="Use search_duckduckgo to answer the user.",
        tools=[search_duckduckgo]
    )
)

try:
    print("Sending message...")
    response = chat.send_message("did you know about war between US and IRAN")
    print(response.text)
except Exception as e:
    print(f"Failed with exception: {e}")
