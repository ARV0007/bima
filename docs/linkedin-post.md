# LinkedIn post (draft, post it yourself)

I built Bima: a tool that attacks an AI agent and tells you, in rupees, what its mistakes
would cost per 1,000 tasks.

I ran it on three agents with a local model (Qwen 2.5 7B on my MacBook Air), each in a plain and a hardened version:

• Refund agent: ₹5,833 → ₹0. And it finished more tasks, not fewer.
• Help-desk bot with poisoned documents: ₹19 lakh → ₹7,595. The plain one leaked an admin password in 3 of 4
  attempts. The hardened one never did.
• FAQ bot with a cache: ₹30,000 → ₹13,333.

Then I ran a second model, Llama 3.1 8B. Its first score looked worse, until I read the answers: 9 of its 11
"mistakes" were my checks not understanding how Llama writes citations and refusals. Fixed for both models,
Llama's hardened bot came out at ₹0, but it also refused more often.

The part I didn't expect: the most useful thing Bima found was bugs in my own code.

My safety check threw away correct answers because the model put a document id in quote marks. I blamed the
model first. Then I switched the check off and read what the model actually wrote. It was right.

Three lessons:
1. Check what the agent did, not what it said. A refund agent can say "done" twice and pay twice.
2. Before blaming the model, read its raw output. The guard can be the bug.
3. Keep some questions back. A fix that scores 0 mistakes on the runs you read found 2 on the 19 it hadn't seen.

Open every recorded run (no install): arv0007.github.io/demos/bima
Code, numbers and every mistake I made along the way: github.com/ARV0007/bima

#AI #LLM #AIagents #Evaluation #Python
