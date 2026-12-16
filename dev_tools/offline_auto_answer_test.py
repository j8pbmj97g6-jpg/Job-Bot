"""Offline test for auto_answer.guess(): best-guess answers for unknown
questions. Pure function -- no browser."""
import sys

sys.path.insert(0, "/Users/rooney/Documents/jobbot")
from jobbot import auto_answer
from jobbot.auto_answer import guess

# Test employers, independent of the real config.yaml.
auto_answer.OWN_EMPLOYERS = ["globex", "initech", "umbrella"]

YN = ["Yes", "No"]
CASES = [
    # (question, field_type, options, expected)
    ("How many years of work experience do you have with Salesforce Marketing Cloud?", "text", None, "10"),
    ("How many years of total experience do you have?", "text", None, "12"),
    ("Total years of professional experience", "text", None, "12"),
    ("Years of experience in Jira", "text", None, "10"),
    ("Please select your total years of professional experience:", "select",
     ["Select an option", "0-3 years", "4-7 years", "8-11 years", "12+ years"], "12+ years"),
    ("Years of experience with SQL", "select", ["Select an option", "1-2", "3-5", "6+"], "6+"),
    ("Years of experience with SQL", "select", ["Select an option", "1-4", "5-8", "9-12"], "9-12"),
    ("Do you have experience with Agile?", "radio", YN, "Yes"),
    ("CSPO, SAFe POPM, CSM, or equivalent agile/product credential.", "radio", YN, "Yes"),
    ("Will you now or in the future require sponsorship for employment visa status?", "radio", YN, "No"),
    ("Are you legally authorized to work in India?", "radio", YN, "Yes"),
    ("Are you legally authorized to work in the United States?", "radio", YN, None),
    ("Are you a veteran or active member of the United States armed forces?", "radio", YN, "No"),
    ("Are you comfortable working from office 5 days a week?", "radio", YN, "Yes"),
    ("Are you comfortable working night shifts?", "radio", YN, "No"),
    ("What is your current CTC?", "text", None, None),
    ("Expected CTC (in LPA)", "text", None, None),
    ("What is your notice period in days?", "text", None, None),
    ("Are you serving notice period?", "radio", YN, None),
    ("How many Salesforce Clouds have you worked on as BA from this basket - Sales, Service, Experience Cloud?", "text", None, None),
    ("How many years of experience do you have as Salesforce Business Analyst?", "text", None, "10"),
    ("Are you currently based in Chennai?", "radio", YN, "No"),
    ("Are you currently based in Bengaluru?", "radio", YN, "Yes"),
    ("This is a role based out of Chennai. Are you open to that?", "radio", YN, "Yes"),
    ("Claims adjudication knowledge - Rating (1-5)", "text", None, "5"),
    ("What is your total experince in Product Management and the Product Owner role?", "text", None, "10"),
    ("What is your total experince in Enterprise SAAS?", "text", None, "10"),
    ("Relevant experiance in Jira", "text", None, "10"),
    ("As this role is urgent , can you join next day if you get selected?", "radio", YN, "Yes"),
    ("Pl note you should have overall 10 + yrs experience for current ongoing project. Do you?", "radio", YN, "Yes"),
    ("Veteran status", "select", ["Select an option",
     "I identify as one or more of the classifications of protected veteran listed above",
     "I am not a protected veteran", "I prefer not to specify"], "I am not a protected veteran"),
    ("Disability status", "radio", ["Yes, I have a disability (or previously had a disability)",
     "No, I do not have a disability", "I do not want to answer"], "No, I do not have a disability"),
    ("Years of experience?", "text", None, "12"),
    ("How many years of experience do you have?", "text", None, "12"),
    ("City", "text", None, "Bangalore"),
    ("Location (city)", "combobox", None, "Bangalore"),
    ("Mobile phone number", "text", None, None),
    ("What is your level of proficiency in English?", "select",
     ["Select an option", "None", "Conversational", "Professional", "Native or bilingual"], "Native or bilingual"),
    ("Gender", "select", ["Select", "Male", "Female", "Prefer not to say"], "Prefer not to say"),
    ("Gender", "select", ["Select", "Male", "Female"], None),
    ("Why do you want to join us?", "text", None, None),
    ("Have you ever worked at Applied Materials as a regular employee, contingent worker, intern?", "radio", YN, "No"),
    ("Are you presently employed by any company within the Booking Holdings group?", "radio", YN, "No"),
    ("Are you comfortable working from the Visa Bangalore office?", "radio", YN, "Yes"),
    ("Have you ever worked for Initech Technologies?", "radio", YN, "Yes"),
    ("Have you worked with Jira?", "radio", YN, "Yes"),
    ("Describe a product decision you made that turned out wrong. How did you find out, and what did you change?", "text", None, None),
    ("How did you hear about this job?*", "text", None, "LinkedIn"),
    ("On a scale of 1-10, rate your SQL skills", "text", None, "9"),
]

ok = True
for q, ft, opts, want in CASES:
    got = guess(q, ft, opts)
    good = got == want
    ok &= good
    print(("PASS" if good else "FAIL") + f": {q[:60]!r} -> {got!r}" + ("" if good else f" (want {want!r})"))
print("ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
