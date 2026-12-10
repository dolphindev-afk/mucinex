# AI chat

The chat uses Pollinations' free, anonymous text API by default. No account or API key is needed. The model picker shows models currently available to this anonymous endpoint; the API currently lists GPT-6 Luna.

Open the AI tab while the site is served locally:

1. Run `python3 server.py` from this folder.
2. Visit [http://127.0.0.1:4173](http://127.0.0.1:4173).
3. Open Dolphin AI and choose the model beside Send.

The free public endpoint is rate-limited per IP (currently one text request every 45 seconds, up to 100 per day), and replies are capped. Availability and limits may change. Prompts are sent to Pollinations; don't send sensitive information. See its [API documentation](https://github.com/pollinations/pollinations/blob/master/APIDOCS.md) and [privacy policy](https://pollinations.ai/privacy).

To use another OpenAI-compatible provider instead, set `AI_BASE_URL`, and set `AI_API_KEY` locally if that provider requires it. Do not put keys in the webpage or share them in chat.
