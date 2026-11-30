# সেটআপ (একবারের কাজ)

## ১. আলাদা পাবলিক রিপো বানান
GitHub-এ নতুন **Public** রিপো (যেমন `lexprep-news`) বানান। এই `news-agent` ফোল্ডারের ভেতরের সবকিছু (`agent/`, `.github/`, `digests/`, `README.md`) ওই রিপোর রুটে তুলুন।
পাবলিক রাখতে হবে যাতে অ্যাপ ফাইল পড়তে পারে। এতে শুধু খবরের সারাংশ থাকে; অ্যাপের কোড বা চাবি থাকে না।
(`.github` ফোল্ডার লুকানো হতে পারে, ওটাও তুলতে ভুলবেন না।)

## ২. চাবি বসান (কখনো কোডে বা চ্যাটে দেবেন না)
রিপো → Settings → Secrets and variables → Actions → **Secrets**:
- `GEMINI_API_KEY` — Google AI Studio থেকে
- `ANTHROPIC_API_KEY` — Anthropic Console থেকে
দুটো দিলে ঘুরিয়ে চলে (আজ একজন লেখে, অন্যজন যাচাই করে; একজনের সীমা শেষ হলে অন্যজন চালায়)। একটা দিলেও চলে, তবে তখন যাচাই ও ঘোরানো হয় না।

## ৩. অনুমতি
Settings → Actions → General → Workflow permissions → **Read and write permissions** এবং **Allow GitHub Actions to create and approve pull requests** চালু করুন।

## ৪. চালান
Actions ট্যাব → news-agent → **Run workflow**। সফল হলে `digests/` ফোল্ডারে আজকের ফাইল আসবে।

## ৫. প্রকাশ পদ্ধতি
ডিফল্টে প্রতিদিন একটি **Pull Request** খোলে; আপনি ফোনে GitHub অ্যাপে দেখে **Merge** করলে অ্যাপে যায় (ভুল তথ্য ঠেকাতে)।
পুরো অটো চান: Settings → Variables → `PUBLISH_MODE` = `direct`।

## ৬. অ্যাপে যুক্ত করুন
অ্যাপের অ্যাডমিন → অ্যাপ কন্ট্রোল → "নিউজ এজেন্টের ঠিকানা"-য় বসান:
`https://raw.githubusercontent.com/আপনার-ইউজারনেম/lexprep-news/main`
সংরক্ষণ করুন। এরপর চলতি ঘটনা পাতা খুললেই সব ফোনে নতুন সারাংশ আসবে।

## সাপ্তাহিক ও মাসিক সংকলন
প্রতি শুক্রবার সাপ্তাহিক, মাসের শেষ দিনে মাসিক সংকলন নিজে তৈরি হয় (দৈনিক ফাইল থেকে গুরুত্বপূর্ণগুলো বাছাই + MCQ নমুনা)। ইচ্ছেমতো চালাতে workflow-এর env-এ `COMPILE=weekly` বা `monthly` দিন। অ্যাপে "সাপ্তাহিক ২৭/১১" নামে দেখায়।

## ঐচ্ছিক Variables
`GEMINI_MODEL`, `ANTHROPIC_MODEL` (মডেলের নাম বদলাতে), `AI_PROVIDERS` (যেমন `gemini,anthropic`),
`USE_SEARCH` = `1` (Gemini-র Google Search দিয়ে RSS-এর বাইরের খবরও খোঁজা)।
খবরের সূত্র বদলাতে `agent/sources.json` সম্পাদনা করুন।
