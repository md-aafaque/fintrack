"""Starter configuration, categories and merchant rules (tuned for Indian bank narrations).

`fin init` copies these into data/*.csv once; after that the CSV files are yours to edit.
"""

from __future__ import annotations

DEFAULT_CONFIG_TOML = """\
# fintrack configuration. Paths are relative to this folder unless absolute.

[paths]
data_dir    = "data"        # transactions.csv, rules, merchant labels, backups
inbox_dir   = "inbox"       # drop new statements here, then run:  fin import
archive_dir = "statements"  # imported originals are filed here by account / year
reports_dir = "reports"     # PDF reports. To read them on your phone, point this at a synced
                            # folder, e.g. "%OneDrive%/Money Reports" on Windows or
                            # "~/Dropbox/Money Reports" (environment variables work)

[owner]
# Your name as banks print it on UPI / IMPS / NEFT transfers, so moving money between
# your own accounts counts as "Self Transfer" instead of income or spending.
# Example: self_names = ["ARJUN MEHTA"]
self_names = []

[accounts]
default_bank = "KOTAK"
# Only used when a statement does not show an account number, e.g. "KOTAK-1234".
default_account = ""

[llm]
# Local model served by Ollama (https://ollama.com). Nothing leaves this computer.
enabled = true
host = "http://127.0.0.1:11434"
model = "qwen2.5:3b"     # ~2 GB download; fits 8 GB RAM. With 16 GB+ try "qwen2.5:7b".
keep_alive = "5m"        # free the model's memory after 5 idle minutes
batch_size = 12          # merchants per categorisation request
auto_start = true        # start "ollama serve" in the background when needed

[report]
layout = "phone"         # phone (narrow pages, large text) | a4 (printable)
fy_start_month = 4       # Indian financial year starts in April
latest_copy = true       # also write "reports/Latest report.pdf"

[insights]
spike_ratio = 1.5        # flag a category at 1.5x its 3-period average...
spike_min_amount = 1000  # ...when it is also at least this many rupees higher
large_txn_count = 8
"""

# kind: income | expense | investment | transfer | auto (auto = by direction:
# money in counts as income, money out as spending)
DEFAULT_CATEGORIES: list[tuple[str, str, str]] = [
    ("Salary", "income", "Salary, wages, stipend or bonus from an employer"),
    ("Interest", "income", "Interest credited on savings, FD or sweep deposits"),
    ("Dividends", "income", "Dividends from shares or mutual funds"),
    ("Cashback & Rewards", "income", "Cashback, rewards and referral credits"),
    ("Other Income", "income", "Freelance or business receipts, tax refunds, sale proceeds"),
    ("Food & Dining", "expense", "Restaurants, cafes, street food, food delivery (Swiggy, Zomato)"),
    ("Groceries", "expense", "Supermarkets, kirana, quick commerce (Blinkit, Zepto, Instamart), milk, vegetables"),
    ("Shopping", "expense", "Online and retail shopping (Amazon, Flipkart, Myntra), clothes, electronics, household items"),
    ("Transport", "expense", "Cabs, autos, metro, bus, parking, tolls, FASTag (Uber, Ola, Rapido)"),
    ("Fuel", "expense", "Petrol, diesel, CNG at fuel stations"),
    ("Travel", "expense", "Flights, trains, long-distance buses, hotels, holidays (IRCTC, MakeMyTrip, IndiGo)"),
    ("Rent & Home", "expense", "House rent, society maintenance, home repairs and services, furniture"),
    ("Bills & Utilities", "expense", "Electricity, water, piped gas, LPG cylinder, DTH"),
    ("Mobile & Internet", "expense", "Mobile recharges and postpaid bills, broadband (Jio, Airtel, Vi)"),
    ("Subscriptions", "expense", "Streaming, music, apps and software subscriptions (Netflix, Spotify, YouTube)"),
    ("Entertainment", "expense", "Movies, events, games, outings (BookMyShow, PVR)"),
    ("Health & Medical", "expense", "Pharmacy, doctor, hospital, diagnostics and lab tests"),
    ("Insurance", "expense", "Life, health and vehicle insurance premiums"),
    ("Education", "expense", "School or college fees, courses, books, exam fees"),
    ("Personal Care", "expense", "Salon, grooming, gym and fitness"),
    ("Gifts & Donations", "expense", "Gifts, donations, charity, religious offerings"),
    ("Fees & Charges", "expense", "Bank charges, penalties, card fees, GST on charges"),
    ("Taxes", "expense", "Income tax, advance tax, property tax, government challans"),
    ("Loans & EMI", "expense", "Loan EMIs and pay-later / BNPL repayments"),
    ("Credit Card Bill", "expense", "Credit card bill payments (the spending happened on the card)"),
    ("Cash Withdrawal", "expense", "ATM and branch cash withdrawals"),
    ("Refunds & Reversals", "expense", "Refunds and failed-payment reversals (they reduce spending)"),
    ("People", "auto", "Money sent to or received from individuals (friends, family, small vendors) via UPI/IMPS/NEFT"),
    ("Investments", "investment", "Mutual funds / SIPs, stocks, PPF, NPS, FD / RD, gold (Zerodha, Groww, BSE StAR MF)"),
    ("Self Transfer", "transfer", "Moves between your own accounts, incl. Kotak ActivMoney sweep to/from FD"),
    ("Uncategorized", "auto", "Not categorised yet"),
]

DEFAULT_ICONS: dict[str, str] = {
    "Salary": "💼", "Interest": "🏦", "Dividends": "📈", "Cashback & Rewards": "🎁", "Other Income": "💰",
    "Food & Dining": "🍽️", "Groceries": "🛒", "Shopping": "🛍️", "Transport": "🚕", "Fuel": "⛽", "Travel": "✈️",
    "Rent & Home": "🏠", "Bills & Utilities": "💡", "Mobile & Internet": "📶", "Subscriptions": "🔁",
    "Entertainment": "🎬", "Health & Medical": "💊", "Insurance": "🛡️", "Education": "🎓", "Personal Care": "💇",
    "Gifts & Donations": "🎀", "Fees & Charges": "🧾", "Taxes": "🏛️", "Loans & EMI": "📅",
    "Credit Card Bill": "💳", "Cash Withdrawal": "🏧", "Refunds & Reversals": "↩️", "People": "👥",
    "Investments": "📊", "Self Transfer": "🔄", "Uncategorized": "❔",
}

# Texts that a bank prints in a fixed form. They beat the general patterns below, which would get them wrong (the fee for
# an ATM isn't cash, a card bill isn't a utility bill), but not a rule that the user wrote. They aren't in rules.csv,
# because a project keeps the one it was created with.
BANK_RULES: list[tuple[str, str, str]] = [
    (r"^FEE-ATM\b", "Fees & Charges", "debit"),
    (r"^CC \d+X+\d{4}\b|^IB BILLPAY DR-\w+-\d+X+\d{4}\b", "Credit Card Bill", "debit"),
]

# When no rule matches, the kind of transaction can still say enough.
CHANNEL_CATEGORIES: dict[tuple[str, str], str] = {
    ("ATM", "debit"): "Cash Withdrawal",
    ("CHARGES", "debit"): "Fees & Charges",
    ("INTEREST", "credit"): "Interest",
}

# The same for a credit card's own statement, before the general patterns: money that arrives there is your payment of the
# bill, not income.
CARD_CATEGORIES: dict[tuple[str, str], str] = {
    ("BILLPAY", "credit"): "Self Transfer",
    ("CHARGES", "debit"): "Fees & Charges",
    ("CHARGES", "credit"): "Fees & Charges",  # one that the bank took back
}

# Ordered: the first matching rule wins. Patterns are case-insensitive regular
# expressions matched against the narration. direction: any | debit | credit
DEFAULT_RULES: list[tuple[str, str, str, str]] = [
    # ---- interest first: sweep-FD interest is income, not a transfer
    (r"INT\.? ?PD\b|INTEREST (PAID|CREDIT|CR)|\bSB ?INT\b|\bINT\.? ?CR\b|CREDIT INTEREST|\bFD INT", "Interest", "credit", ""),
    # ---- moves between your own money (excluded from income and spending)
    (r"\bSWEEP\b|\bSWP\b|ACTIV ?MONEY|AUTO ?SWEEP", "Self Transfer", "any", "Kotak ActivMoney sweep to/from FD"),
    (r"SELF ?TRANSFER|TRANSFER TO SELF|TRF TO SELF|TO OWN A/?C|OWN ACCOUNT|SELF A/?C", "Self Transfer", "any", ""),
    # ---- income
    (r"SALARY|\bSAL\b|PAYROLL|STIPEND", "Salary", "credit", ""),
    (r"DIVIDEND|\bDIV\b|INTERIM DIV|FINAL DIV", "Dividends", "credit", ""),
    (r"INCOME ?TAX ?REFUND|\bITD\b.*REFUND|TAX ?REFUND|\bCPC\b.*REFUND", "Other Income", "credit", "Income-tax refund"),
    (r"CASHBACK|CASH BACK|\bREWARDS?\b|REFERRAL", "Cashback & Rewards", "credit", ""),
    # ---- investing, insurance, debt
    (r"ZERODHA|GROWW|NEXTBILLION|UPSTOX|\bRKSV\b|ANGEL ?ONE|ANGEL BROKING|5 ?PAISA|PAYTM MONEY|KUVERA|INDMONEY|"
     r"INDSTOCKS|SMALLCASE|\bDHAN\b|FYERS|ICICI ?SEC|ICICIDIRECT|HDFC ?SEC|KOTAK ?SEC|MOTILAL|SHAREKHAN|"
     r"MUTUAL ?FUND|\bMF\b|\bSIP\b|\bCAMS\b|CAMSPAY|KFIN|KARVY|BSE ?LTD|BSE LIMITED|BSE ?STAR|BSESTAR|\bICCL\b|"
     r"INDIAN CLEARING|NSE CLEARING|\bNSCCL\b|\bNSDL\b|\bCDSL\b|\bPPF\b|\bNPS\b|NATIONAL PENSION|"
     r"SOVEREIGN GOLD|\bSGB\b|\bELSS\b|(?<!CARD )(?<!DC )\bAMC\b(?! ?(CHG|CHRG|CHARGE|FEE))|"
     r"ASSET MANAGEMENT|DIGIGOLD|SAFEGOLD|AUGMONT|MMTC|"
     r"FIXED DEPOSIT|RECURRING DEPOSIT|\bFD (BOOK|OPEN)|\bRD INST", "Investments", "any", ""),
    (r"INSURANCE|\bLIC\b|LIFE INS|HDFC ?LIFE|HDFC ?ERGO|ICICI ?PRU(DENTIAL)? ?LIFE|ICICI ?LOMBARD|SBI ?LIFE|"
     r"SBI ?GENERAL|MAX ?LIFE|AXIS ?MAX|TATA ?AIA|TATA ?AIG|BAJAJ ?ALLIANZ|STAR ?HEALTH|NIVA ?BUPA|MAX ?BUPA|"
     r"CARE ?HEALTH|DIGIT ?INS|GO ?DIGIT|\bACKO\b|POLICY ?BAZAAR|NEW INDIA ASSURANCE|UNITED INDIA|ORIENTAL INS|"
     r"KOTAK ?(MAHINDRA )?LIFE|PNB ?METLIFE|CANARA ?HSBC|BHARTI ?AXA|EDELWEISS ?TOKIO", "Insurance", "debit", ""),
    (r"\bEMI\b|\bLOAN\b|BAJAJ ?FIN|HOME CREDIT|TATA CAPITAL|HDB FIN|FULLERTON|L ?& ?T FIN|MUTHOOT|MANAPPURAM|"
     r"KREDITBEE|MONEY ?VIEW|NAVI ?FIN|LAZYPAY|\bSIMPL\b|\bSLICE\b|ZESTMONEY|PAY ?LATER|\bFIBE\b|EARLY ?SALARY|"
     r"\bCASHE\b|MPOKKET|POONAWALLA|CHOLAMANDALAM|SHRIRAM FIN|MAHINDRA FIN", "Loans & EMI", "debit", ""),
    (r"CREDIT ?CARD|\bCC ?(BILL|PAYMENT|PMT)|CCPAYMENT|CARD ?BILL|\bCRED\b|CRED ?CLUB|DREAMPLUG|\bAMEX\b|"
     r"AMERICAN EXPRESS|SBI ?CARDS?\b|SBICARD|ONE ?CARD|FPL ?TECH|BOBCARD", "Credit Card Bill", "debit", ""),
    # ---- cash and bank charges
    (r"^ATW\b|^ATM\b|^ATL/|ATM ?WDL|CASH ?WDL|\bNWD\b|CASH WITHDRAWAL|\bATM\b", "Cash Withdrawal", "debit", ""),
    (r"CHRG|CHARGES?\b|SMS ALERT|ANNUAL FEE|CARD FEE|DCARD|\bAMC ?(CHG|CHARGE|FEE)|(CARD|DC) AMC|MIN ?BAL|"
     r"NON[- ]?MAINT|PENALTY|GST ON|"
     r"\bIGST\b|\bCGST\b|\bSGST\b|CONVENIENCE FEE", "Fees & Charges", "debit", ""),
    (r"INCOME ?TAX|\bTDS\b|ADVANCE TAX|SELF ASSESSMENT|\bCBDT\b|TIN ?NSDL|\bOLTAS\b|GSTN? ?(PAYMENT|CHALLAN)|"
     r"PROPERTY TAX|PROFESSION(AL)? TAX|\bPTAX\b|E-?PAY TAX|CHALLAN|\bBBMP\b|\bMCGM\b|\bGHMC\b|PARIVAHAN|\bRTO\b",
     "Taxes", "debit", ""),
    # ---- everyday spending
    (r"NETFLIX|SPOTIFY|HOTSTAR|DISNEY|JIO ?CINEMA|SONY ?LIV|\bZEE5\b|AMAZON ?PRIME|PRIME ?VIDEO|YOUTUBE|"
     r"YT PREMIUM|GOOGLE ?PLAY|GOOGLE ?ONE|GOOGLE ?STORAGE|APPLE\.COM|APPLE SERVICES|APPLE MEDIA|ITUNES|AUDIBLE|"
     r"KINDLE UNLIMITED|CHATGPT|OPENAI|ANTHROPIC|CLAUDE\.AI|MICROSOFT|XBOX GAME PASS|\bADOBE\b|\bCANVA\b|"
     r"\bNOTION\b|DROPBOX|LINKEDIN|SWIGGY ONE|ZOMATO GOLD|TIMES PRIME|\bGAANA\b|\bWYNK\b|SAAVN|MX ?PLAYER|"
     r"SUN ?NXT|DUOLINGO|HEADSPACE", "Subscriptions", "debit", ""),
    (r"INSTAMART|BLINKIT|GROFERS|ZEPTO|BIG ?BASKET|BB ?NOW|\bDMART\b|AVENUE SUPERMARTS|RELIANCE (FRESH|SMART|RETAIL)|"
     r"JIOMART|MORE RETAIL|MORE SUPERMARKET|SPENCER|NATURE.?S BASKET|STAR BAZAAR|\bSPAR\b|EASYDAY|VISHAL MEGA MART|"
     r"RATNADEEP|KIRANA|SUPER ?MARKET|HYPERMARKET|GROCER|PROVISION|GENERAL STORE|MILKBASKET|COUNTRY DELIGHT|"
     r"AKSHAYAKALPA|HERITAGE FOODS|NANDINI|MOTHER DAIRY|\bAMUL\b|DAIRY|FRESH ?TO ?HOME|LICIOUS|DUNZO|"
     r"VEGETABLE|FRUITS?\b", "Groceries", "any", ""),
    (r"SWIGGY|ZOMATO|EAT ?SURE|EATCLUB|DOMINO|PIZZA|MCDONALD|\bKFC\b|BURGER|STARBUCKS|\bCAFE|COFFEE|CHAAYOS|"
     r"CHAI POINT|FAASOS|BEHROUZ|\bBOX8\b|HALDIRAM|BIKANERVALA|RESTAURANT|RESTRO|DHABA|BIRYANI|BAKERY|BAKERS|"
     r"SWEETS|MITHAI|KITCHEN|EATERY|CANTEEN|\bMESS\b|TIFFIN|JUICE|ICE ?CREAM|CREAMERY|BARBEQUE|\bBBQ\b|"
     r"WOW ?MOMO|SUBWAY|TACO BELL|DUNKIN|THEOBROMA|KRISPY|BASKIN|THIRD WAVE|BLUE TOKAI|BREW|\bPUB\b|LOUNGE|"
     r"UDUPI|FOOD ?COURT|MAGICPIN|\bFOODS?\b", "Food & Dining", "any", ""),
    (r"PETROL|DIESEL|\bFUELS?\b|\bHPCL\b|\bBPCL\b|\bIOCL\b|INDIAN ?OIL|HINDUSTAN PETROLEUM|BHARAT PETROLEUM|\bSHELL\b|"
     r"NAYARA|RELIANCE ?BP|JIO[ -]?BP|FILLING STATION|SERVICE STATION|\bCNG\b|HP ?PAY", "Fuel", "debit", ""),
    (r"\bUBER\b|OLA ?CABS|\bOLA\b|ANI TECHNOLOGIES|RAPIDO|ROPPEN|BLU ?SMART|NAMMA ?YATRI|METRO ?RAIL|\bDMRC\b|"
     r"\bBMRCL\b|\bMMRCL\b|\bCMRL\b|\bHMRL\b|DELHI METRO|MUMBAI METRO|NAMMA METRO|METRO CARD|FASTAG|\bNETC\b|"
     r"\bTOLL|PARKING|\bBMTC\b|\bDTC\b|\bKSRTC\b|\bMSRTC\b|\bTSRTC\b|\bAPSRTC\b|AUTO ?RICKSHAW|\bYULU\b|"
     r"\bBOUNCE\b|\bVOGO\b", "Transport", "debit", ""),
    (r"IRCTC|MAKE ?MY ?TRIP|\bMMT\b|GOIBIBO|IBIBO|CLEARTRIP|\bYATRA\b|EASE ?MY ?TRIP|IXIGO|REDBUS|ABHIBUS|"
     r"INDIGO|INTERGLOBE|AIR ?INDIA|VISTARA|AKASA|SPICE ?JET|AIR ?ASIA|\bOYO\b|ORAVEL|AIRBNB|BOOKING\.COM|AGODA|"
     r"EXPEDIA|TREEBO|FAB ?HOTELS|ZOSTEL|THOMAS COOK|\bSOTC\b|MARRIOTT|\bHYATT\b|HILTON|LEMON TREE|GINGER HOTEL|"
     r"HOLIDAY INN|RADISSON", "Travel", "any", ""),
    (r"ELECTRICITY|ELEC BILL|POWER (BILL|DISTRIBUTION|SUPPLY)|BESCOM|MSEDCL|MAHADISCOM|MAHAVITARAN|TATA ?POWER|"
     r"ADANI ?ELEC|\bBSES\b|TORRENT POWER|\bCESC\b|\bTNEB\b|TANGEDCO|\bKSEB\b|APSPDCL|APEPDCL|TSSPDCL|TSNPDCL|"
     r"\bUPPCL\b|\bPSPCL\b|DHBVN|UHBVN|JVVNL|AVVNL|JDVVNL|WBSEDCL|NBPDCL|SBPDCL|MGVCL|PGVCL|DGVCL|UGVCL|CSPDCL|"
     r"HESCOM|GESCOM|MESCOM|CESCOM|WATER (BILL|BOARD|SUPPLY|TAX)|JAL BOARD|BWSSB|HMWSSB|MAHANAGAR GAS|"
     r"INDRAPRASTHA GAS|\bIGL\b|ADANI (TOTAL )?GAS|GUJARAT GAS|GAIL GAS|PIPED GAS|\bPNG\b|\bLPG\b|INDANE|HP ?GAS|"
     r"BHARAT ?GAS|TATA ?PLAY(?! ?FIBER)|TATA ?SKY|DISH ?TV|\bD2H\b|SUN DIRECT|AIRTEL (DTH|DIGITAL TV)|\bDTH\b|"
     r"\bBBPS\b|BILL ?PAY", "Bills & Utilities", "debit", ""),
    (r"AIRTEL|RELIANCE ?JIO|\bJIO\b|JIO ?FIBER|VODAFONE|VODA ?IDEA|\bVI (POSTPAID|PREPAID|RECHARGE|BILL)|"
     r"IDEA CELLULAR|\bBSNL\b|\bMTNL\b|ACT ?FIBERNET|ATRIA CONVERGENCE|HATHWAY|TATA PLAY FIBER|EXCITEL|"
     r"YOU BROADBAND|SPECTRA|RAILWIRE|BROADBAND|FIBERNET|RECHARGE|PREPAID|POSTPAID", "Mobile & Internet", "debit", ""),
    (r"AMAZON|AMZN|FLIPKART|MYNTRA|\bAJIO\b|MEESHO|NYKAA|TATA ?CLIQ|SNAPDEAL|SHOPSY|FIRSTCRY|LENSKART|DECATHLON|"
     r"\bIKEA\b|CROMA|RELIANCE DIGITAL|VIJAY SALES|\bTRENDS\b|WESTSIDE|PANTALOONS|LIFESTYLE|SHOPPERS STOP|"
     r"MAX FASHION|\bH ?& ?M\b|\bZARA\b|UNIQLO|\bPUMA\b|\bNIKE\b|ADIDAS|BEWAKOOF|SOULED STORE|\bBOAT\b|"
     r"IMAGINE STORE|APPLE STORE|SAMSUNG|XIAOMI|ONEPLUS|PEPPERFRY|URBAN LADDER|WAKEFIT|HOME ?CENTRE|PURPLLE|"
     r"MAMAEARTH|\bBATA\b|MANYAVAR|FABINDIA|\bBIBA\b|ZUDIO|\bV ?MART\b|STATIONERY|ELECTRONICS|HARDWARE|"
     r"FURNITURE|JEWELL|TANISHQ|CARATLANE|CHUMBAK", "Shopping", "any", ""),
    (r"PHARMACY|\bPHARMA\b|CHEMIST|DRUG|MEDICAL|MEDICOS|APOLLO|PHARMEASY|NETMEDS|\b1 ?MG\b|MEDPLUS|"
     r"WELLNESS FOREVER|HOSPITAL|CLINIC|DIAGNOSTIC|PATH ?LAB|DR ?LAL|THYROCARE|METROPOLIS|PRACTO|HEALTHIANS|"
     r"DENTAL|DENTIST|NURSING HOME|MAX HEALTHCARE|FORTIS|MANIPAL HOSP|NARAYANA HEALTH|\bASTER\b|MEDANTA|"
     r"CLOUDNINE|HEALTHCARE|OPTICAL|EYE ?CARE|PHYSIO", "Health & Medical", "debit", ""),
    (r"SCHOOL|COLLEGE|UNIVERSITY|VIDYALAYA|ACADEMY|TUITION|COACHING|INSTITUTE|BYJU|UNACADEMY|VEDANTU|"
     r"PHYSICS ?WALLAH|UDEMY|COURSERA|\bEDX\b|UPGRAD|SIMPLILEARN|GREAT LEARNING|SCALER|LEETCODE|EXAM FEE|"
     r"ADMISSION|BOOK ?(STORE|DEPOT|HOUSE)|EDUCATION", "Education", "debit", ""),
    (r"BOOK ?MY ?SHOW|BIGTREE|\bPVR\b|\bINOX\b|CINEPOLIS|CINEMA|MULTIPLEX|PAYTM INSIDER|DISTRICT APP|\bSTEAM\b|"
     r"STEAMGAMES|PLAYSTATION|SONY INTERACTIVE|\bXBOX\b|EPIC GAMES|DREAM ?11|\bMPL\b|WINZO|RUMMY|POKER|"
     r"MY11CIRCLE|GAMING|WONDERLA|IMAGICA|SMAAASH|TIMEZONE|AMUSEMENT|WATER PARK", "Entertainment", "debit", ""),
    (r"SALON|\bSPA\b|PARLOU?R|BARBER|\bHAIR|GROOMING|CULT\.? ?FIT|CUREFIT|\bGYM\b|FITNESS|\bYOGA\b|LAKME|"
     r"NATURALS SALON|JAWED HABIB|ENRICH SALON|TONI ?& ?GUY|LOOKS SALON|URBAN ?COMPANY|URBANCLAP|BODYCRAFT",
     "Personal Care", "debit", ""),
    (r"\bRENT\b|HOUSE RENT|ROOM RENT|\bRENTAL\b|NO ?BROKER|MYGATE|APNA ?COMPLEX|SOCIETY MAINT|MAINTENANCE|"
     r"\bSOCIETY\b|\bRWA\b|NESTAWAY|STANZA LIVING|\bZOLO\b|HOUSING\.COM|MAGICBRICKS|FURLENCO|RENTOMOJO|"
     r"LIVSPACE|CARPENTER|PLUMBER|ELECTRICIAN|PEST CONTROL|LAUNDRY|DRY ?CLEAN|\bMAID\b|HOUSEKEEPING",
     "Rent & Home", "debit", ""),
    (r"DONATION|CHARITY|CHARITABLE|\bNGO\b|RELIEF FUND|PM ?CARES|GIVE ?INDIA|KETTO|MILAAP|AKSHAYA PATRA|\bCRY\b|"
     r"HELPAGE|UNICEF|SMILE FOUNDATION|GOONJ|TEMPLE|MANDIR|DEVASTHANAM|\bTTD\b|TIRUMALA|GURUDWARA|\bMASJID\b|"
     r"DARGAH|CHURCH|ISKCON|\bGIFTS?\b", "Gifts & Donations", "debit", ""),
    # ---- generic refunds last, so a known merchant's refund nets against its own category
    (r"REFUND|REVERSAL|\bREV\b|\bRVSL\b|REVERSED|CHARGE ?BACK|\bRET\b|RETURN", "Refunds & Reversals", "credit", ""),
]
