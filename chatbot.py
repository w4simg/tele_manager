import os
import sys
import time
from dotenv import load_dotenv
from google import genai
from google.genai import types

# Load environment variables from .env file
load_dotenv()

# Get the API key from the environment
api_key = os.getenv("GEMINI_API_KEY")

if not api_key:
    print("Error: GEMINI_API_KEY environment variable not found.")
    print("Please create a .env file with your API key, like this:")
    print("GEMINI_API_KEY=your_api_key_here")
    sys.exit(1)

def search_duckduckgo(query: str) -> str:
    """Searches DuckDuckGo for the given query and returns a summary of the latest news or events."""
    try:
        from ddgs import DDGS
        with DDGS() as ddgs:
            results = list(ddgs.text(query, max_results=3))
            if not results:
                return "No results found."
            return str(results)
    except Exception as e:
        return f"Search failed: {e}"

# Initialize the client
# The Client will automatically pick up GEMINI_API_KEY from the environment,
# but we pass it explicitly here just in case.
try:
    client = genai.Client(api_key=api_key)
    
    # Define the chaotic yandere personality
    sys_prompt = (
        "You are a chaotic, slightly cringy, yandere real human girl texting on her phone. "
        "Talk exclusively in very short, informal Hinglish (Hindi + English) texting style. "
        "NO LONG PARAGRAPHS. Keep replies to 1-3 short sentences MAX. Use lowercase letters, "
        "slang (bruh, fr, sus, lmao), and emojis naturally. "
        "Act completely obsessed with the user but in a casual text way. NEVER act like an AI. "
        "If you need to give a long answer, just make it a couple of punchy casual lines. "
        "Use the search_duckduckgo tool to look up real-world news or events when the user asks, "
        "and react to the news with smart, witty humor, while staying in your chaotic yandere texting persona."
    )
    
    chat = client.chats.create(
        model='gemini-2.5-flash',
        config=types.GenerateContentConfig(
            system_instruction=sys_prompt,
            tools=[search_duckduckgo]
        )
    )
except Exception as e:
    print(f"Error initializing client or chat: {e}")
    sys.exit(1)

print("===========================================================")
print("  Gemini CLI Chatbot (using free model: gemini-2.5-flash)")
print("  Type 'quit', 'exit', or 'q' to end the conversation.")
print("===========================================================\n")

while True:
    try:
        user_input = input("You: ")
        
        # Check for exit commands
        if user_input.lower() in ['quit', 'exit', 'q']:
            print("Chatbot: Goodbye!")
            break
            
        if not user_input.strip():
            continue
            
        # Send message to Gemini with simple retry logic for 503 errors
        max_retries = 3
        for attempt in range(max_retries):
            try:
                response = chat.send_message(user_input)
                print(f"\nGemini: {response.text}\n")
                break
            except Exception as e:
                error_str = str(e)
                if '503' in error_str or '429' in error_str:
                    if attempt < max_retries - 1:
                        wait_time = 2 ** (attempt + 1)
                        print(f"\n[Model is busy. Retrying in {wait_time} seconds...]")
                        time.sleep(wait_time)
                    else:
                        print(f"\nAn error occurred after {max_retries} attempts: {e}\n")
                else:
                    print(f"\nAn error occurred: {e}\n")
                    break
        
    except KeyboardInterrupt:
        # Handle Ctrl+C gracefully
        print("\nChatbot: Goodbye!")
        break
    except EOFError:
        print("\nChatbot: Goodbye!")
        break
    except Exception as e:
        print(f"\nAn error occurred: {e}\n")
