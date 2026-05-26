import os
from dotenv import load_dotenv
from google import genai
from google.genai import types

load_dotenv()
api_key = os.getenv("GEMINI_API_KEY")
client = genai.Client(api_key=api_key)

def search_duckduckgo(query: str) -> str:
    """Searches DuckDuckGo for the given query and returns a summary of the results."""
    return f"Dummy search results for {query}: The sky is green today."

try:
    chat = client.chats.create(
        model='gemini-2.5-flash',
        config=types.GenerateContentConfig(
            system_instruction="You are a helpful assistant. Use the search_duckduckgo tool to find the color of the sky today.",
            tools=[search_duckduckgo],
            temperature=0.0
        )
    )
    response = chat.send_message("What is the color of the sky today?")
    print(f"Response: {response.text}")
except Exception as e:
    print(f"Error: {e}")
