"""Small word lists that make the English-only filter reliable on short reviews,
where langdetect often mislabels English ("groww app is very good" -> Afrikaans)
and Hinglish as Indonesian, Swahili, etc."""

from __future__ import annotations

# Words that only appear in Hindi / Hinglish. Ambiguous ones (me, to, so, no, hi, main, pe)
# and English look-alikes (tab) are deliberately left out.
HINGLISH_MARKERS = frozenset("""
hai hain hoga hogi nahi nahin nhi kya kyu kyun kyon acha accha achha achchha bahut bahot bohot
bhut bht yaar yrr kar karo kro karna karte karta karti raha rahi rahe rha rhi rhe hota hoti hote
wala wale wali ye yeh woh wo toh mein aur bhi kuch kuchh kaise kese paisa pesa paise pese liye
thoda thodi ka ki ke ko se ji bhai kab kb gaya gya gayi gyi diya liya lagao lagta lagti sab sabse
kaun deta deti dete isko usko unko mujhe mujhko hum humko humein apna apne apni jitna mumkin
abhi agar lekin magar kaam kam koi kisi jab yaha yahan waha wahan dikkat pareshan bekar
bakwas ekdum bilkul matlab samajh nikal nikalne nikalta milta milti mila mili chahiye karke
krke krna krte hua hui hue ho jata jati jate rakha rakho bata batao dekho dekh khatam
""".split())

# Common English words plus app / investing vocabulary seen in reviews.
ENGLISH_WORDS = frozenset("""
a about above account accounts across actually add added after again against all allow allows
almost also always am amazing amount an and another any anyone anything app apps are as ask
asked at available average awesome bad bank be beautiful because been before beginner beginners
being best better between big both brilliant broker brokerage brokers bug bugs but buy by call
can cannot cant care cash change changed changes charge charged charges chart charts check clean
come comfortable company complete completely confusing contact could crash crashes crashing
customer customers data day days deducted demat details did didn different do does doesn doing
don done down due during each easily easy either else enough enter error even ever every
everything excellent experience fail failed fails fast features fee fees few file find fine first
fix fixed for found free friendly from full fund funds get getting give given go going gold good
got great groww grow had happy has have having he helpful help helps her here high him his hours
how however i if im important improve in india indian information instead interface invest
invested investing investment investments investor investors is issue issues it its just keep
kind know late learn less like limit little long look looking lost lot lots love made make many
market markets may me money month months more most much must mutual my need needs never new
next nice no not nothing now of off offer offered offers ok okay on one only open option
options or order orders other our out over overall page pay payment people perfect platform
please plus poor portfolio price prices problem problems process provide provides quick quickly
rather really reason received recommend refund reply request response return returns right s
safe same satisfied say says see sell service services share shares should show shows simple
since sip slow smooth so solve solved some something soon start started still stock stocks stuck
super support sure system t take taken team terrible than thank thanks that the their them then
there these they thing things this those through time times to today too took total trade
trader traders trading transaction trust trustworthy try trying two ui under understand unable
until up update updated updates upi us use used useful user users using ux value very via wait
want was waste way we well were what when where which while who why will with withdraw
withdrawal within without work working works worst would wrong year years yes yet you your
ll ve re d m ipo kyc nse bse sebi fno f o nifty sensex intraday etf etfs gtt mtf sl
""".split())

ENGLISH_SHARE_TO_KEEP = 0.6
# One Hindi word in an otherwise English review ("Yaar.. What A Great App") is tolerated
# when at least this share of words is common English.
ENGLISH_SHARE_WITH_ONE_MARKER = 0.8
