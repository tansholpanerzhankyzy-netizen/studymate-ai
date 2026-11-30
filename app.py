"""StudyMate AI: student learning assistant prototype (Kazakh UI)."""
import io
from zoneinfo import ZoneInfo
from datetime import datetime
import json
import os
import re
from datetime import date, timedelta
from collections import Counter

import fitz
import requests
import streamlit as st
from docx import Document

st.set_page_config(page_title="StudyMate AI", page_icon="🎓", layout="wide")
st.markdown("""<style>
.block-container {max-width:1050px;padding-top:2rem}
[data-testid="stMetric"] {border:1px solid #8885;padding:16px;border-radius:16px}
.stButton button {border-radius:12px;min-height:44px}
.hero {background:linear-gradient(120deg,#4338ca,#7c3aed);color:white;padding:30px;border-radius:22px;margin-bottom:22px}
.hero h1 {color:white;margin:0;font-size:2.4rem}.hero p {color:#ede9fe;margin:8px 0 0}
</style>""", unsafe_allow_html=True)

STOP = set("және немесе бірақ үшін бұл сол осы мен де да те та бір ол олар оның менің сіздің бойынша туралы ғана бар жоқ өте емес деп болып әрі арқылы кейін кезде оқу сабақ студент мәтін материал ақпарат сұрақ жауап the and with from that this are was have has into your about then when where what which".split())

def extract_text(upload):
    if upload is None:
        return ""
    raw = upload.getvalue()
    name = upload.name.lower()
    if name.endswith(".pdf"):
        with fitz.open(stream=raw, filetype="pdf") as pdf:
            if len(pdf)>100:
                raise ValueError("PDF 100 беттен аспауы керек")
            return "\n".join(page.get_text() for page in pdf)
    if name.endswith(".docx"):
        doc = Document(io.BytesIO(raw))
        parts = [p.text for p in doc.paragraphs]
        for table in doc.tables:
            for row in table.rows:
                parts.append(" | ".join(cell.text for cell in row.cells))
        return "\n".join(parts)
    return raw.decode("utf-8-sig", errors="replace")

def sentences(text):
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if len(s.strip()) >= 25]

def keywords(text, n=12):
    tokens = re.findall(r"[\wӘәҒғҚқҢңӨөҰұҮүҺһІі]+", text.lower())
    return [w for w,_ in Counter(w for w in tokens if len(w)>=4 and w not in STOP).most_common(n)]

def local_summary(text):
    ss=sentences(text)
    if not ss:
        return "Мазмұнды мәтін жеткіліксіз. Көбірек материал енгізіңіз."
    freq=Counter(keywords(text, 25))
    rated=sorted(enumerate(ss), key=lambda pair: sum(freq[w] for w in re.findall(r"\w+",pair[1].lower())),reverse=True)
    selected=sorted(rated[:min(6,len(ss))],key=lambda pair:pair[0])
    return "\n\n".join("• "+s for _,s in selected)

def local_quiz(text, count=5):
    """Simple extractive review prompts, not hallucinated multiple choice."""
    ss=sentences(text)
    key=keywords(text, 25)
    questions=[]
    for s in ss:
        found=next((w for w in key if re.search(r"(?i)(?<!\w)"+re.escape(w)+r"(?!\w)",s)),None)
        if not found: continue
        pattern=re.compile(r"(?i)(?<!\w)"+re.escape(found)+r"(?!\w)")
        masked=pattern.sub("_____",s,count=1)
        if masked==s: continue
        questions.append({"question":"Бос орынды толтырыңыз: "+masked,"answer":found,"topic":found,"kind":"fill"})
        if len(questions)>=count: break
    return questions

def gemini_call(api_key, model, instruction, text):
    # The key is sent only to the official Google Generative Language endpoint.
    url=f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    payload={"contents":[{"parts":[{"text":instruction+"\n\nОҚУ МАТЕРИАЛЫ:\n"+text[:35000]}]}],
             "generationConfig":{"temperature":0.25,"responseMimeType":"application/json"}}
    r=requests.post(url,headers={"x-goog-api-key":api_key},json=payload,timeout=55)
    r.raise_for_status()
    result=r.json()
    content=result["candidates"][0]["content"]["parts"][0]["text"]
    return json.loads(content)

def ai_summary(key,model,text):
    instruction='Қазақша қысқа әрі дәл конспект жаса. Тек берілген мәтінге сүйен. JSON объект: {"title":"...","summary":["..."],"topics":["..."]}. summary 5-8 тармақ, topics 3-6 тақырып.'
    result=gemini_call(key,model,instruction,text)
    if not isinstance(result.get("summary"),list): raise ValueError("ЖИ жауап форматы сәйкес емес")
    return result

def ai_quiz(key,model,text,n):
    instruction=f'''Берілген материал бойынша қазақ тілінде {n} көп таңдаулы тест сұрағын дайында. Ойдан факт қоспа. Дәл JSON объект қайтар: {{"questions":[{{"question":"...","options":["A","B","C","D"],"answer_index":0,"topic":"...","explanation":"..."}}]}}. Әр сұрақта 4 бірегей жауап, answer_index 0..3 бүтін сан. Қате нұсқалар шындыққа ұқсас, бірақ материалға қайшы болсын.'''
    result=gemini_call(key,model,instruction,text)
    q=result.get("questions",[])
    good=[]
    for item in q:
        if (isinstance(item.get("options"),list) and len(item["options"])==4 and
            isinstance(item.get("answer_index"),int) and 0<=item["answer_index"]<4 and item.get("question")):
            good.append(item)
    if not good: raise ValueError("ЖИ тест құрастыра алмады")
    return good

def plan(deadline, hours, weak_topics, topics):
    days=(deadline-datetime.now(ZoneInfo("Asia/Almaty")).date()).days+1
    if days<=0:return []
    focus=list(dict.fromkeys(weak_topics + topics)) or ["Оқу материалын қайталау"]
    result=[]
    for i in range(min(days,45)):
        topic=focus[i%len(focus)]
        activity=("Әлсіз тақырыпты қайталау және мысал шығару" if topic in weak_topics else "Конспект оқу және өзін-өзі тексеру")
        if i==days-1:activity="Жалпы қайталау және қорытынды тест"
        result.append({"Күн":str(datetime.now(ZoneInfo("Asia/Almaty")).date()+timedelta(days=i)),"Тақырып":topic,"Тапсырма":activity,"Уақыт":f"{hours:.1f} сағ"})
    return result

for key,default in {"material":"","summary":None,"quiz":[],"results":[],"quiz_version":0,"mode":"","topics":[],"schedule":[]}.items():
    if key not in st.session_state:st.session_state[key]=default

st.markdown('<div class="hero"><h1>🎓 StudyMate AI</h1><p>Ақылды оқу. Сенімді дайындық.</p><p>Оқу материалын конспектке, тестке және жеке жоспарға айналдырыңыз.</p></div>',unsafe_allow_html=True)
try: saved=st.secrets.get("GEMINI_API_KEY", "")
except Exception: saved=""
api_key=os.getenv("GEMINI_API_KEY",saved)
model="gemini-3-flash-preview"
with st.sidebar:
    st.header("StudyMate AI")
    st.caption("Сіздің жеке оқу көмекшіңіз")
    st.write("1. Материалды қосыңыз\n\n2. Конспект жасаңыз\n\n3. Тест тапсырыңыз\n\n4. Оқу жоспарын алыңыз")
    st.caption("Құпия немесе жеке құжаттарды жүктемеңіз. Мәтін ЖИ қызметіне жіберіледі.")
    if not api_key: st.warning("Демонстрациялық режим: генеративті ЖИ қосылмаған.")
with st.expander("Қалай қолдануға болады?",expanded=not bool(st.session_state.material)):
    st.write("PDF, Word немесе TXT файлын таңдаңыз. Материалды сақтаған соң конспект пен тест бөлімдеріне өтіңіз. Тест нәтижесі бойынша жеке жоспар құрыңыз.")
tab1,tab2,tab3,tab4=st.tabs(["1 · Материал", "2 · Конспект", "3 · Тест", "4 · Оқу жоспары"])
with tab1:
    st.subheader("Оқу материалын қосу")
    st.info("Файлды таңдаңыз немесе мәтінді енгізіңіз. PDF мәтіндік болуы керек. Ең үлкен көлемі — 15 МБ. Содан кейін «Материалды сақтау» батырмасын басыңыз.")
    upload=st.file_uploader("PDF, DOCX немесе TXT",type=["pdf","docx","txt"],max_upload_size=15)
    typed=st.text_area("Немесе мәтінді осы жерге қойыңыз",height=180)
    if st.button("Материалды сақтау",type="primary"):
        try:
            content=typed.strip() or extract_text(upload).strip()
            if len(content)<100: st.warning("Кемінде 100 таңбалық мәтін қажет. Сканерленген PDF үшін мәтінді тану (OCR) бұл нұсқада жоқ.")
            else:
                st.session_state.material=content[:100000]
                st.session_state.summary=None
                st.session_state.quiz=[]
                st.session_state.results=[]
                st.session_state.schedule=[]
                st.session_state.topics=keywords(content,8)
                st.success(f"Материал сақталды: {len(content):,} таңба")
        except Exception as e:st.error(f"Файлды оқу қатесі: {e}")
    if st.session_state.material:
        st.metric("Мәтін көлемі",f"{len(st.session_state.material):,} таңба")
        st.text_area("Алынған мәтіннің басы",st.session_state.material[:1500],height=150,disabled=True)

with tab2:
    st.subheader("Автоматты конспект")
    if st.button("Конспект жасау",disabled=not bool(st.session_state.material)):
        if api_key:
            try:
                with st.spinner("ЖИ материалды талдап, конспект дайындауда..."):
                    result=ai_summary(api_key,model,st.session_state.material)
                st.session_state.summary="\n\n".join("• "+str(s) for s in result["summary"])
                st.session_state.topics=[str(t) for t in result.get("topics",[])][:10] or keywords(st.session_state.material,8)
                st.session_state.mode="Gemini API"
            except Exception:st.error("ЖИ уақытша жауап бермеді. Кейін қайта көріңіз.")
        else:
            st.session_state.summary=local_summary(st.session_state.material)
            st.session_state.mode="Жергілікті демонстрация"
    if st.session_state.summary:
        st.caption("Режим: "+st.session_state.mode)
        st.markdown(st.session_state.summary)
        st.download_button("Конспектті TXT ретінде жүктеу",st.session_state.summary,file_name="studymate_konspekt.txt")

with tab3:
    st.subheader("Материал бойынша тест")
    n=st.slider("Сұрақ саны",3,10,5)
    if st.button("Жаңа тест құрастыру",disabled=not bool(st.session_state.material)):
        if api_key:
            try:
                with st.spinner("ЖИ тест сұрақтарын дайындауда..."):
                    st.session_state.quiz=ai_quiz(api_key,model,st.session_state.material,n)
                st.session_state.mode="Gemini API"
            except Exception:st.error("ЖИ уақытша жауап бермеді. Кейін қайта көріңіз.")
        else:
            st.session_state.quiz=local_quiz(st.session_state.material,n)
            st.session_state.mode="Жергілікті демонстрация"
        st.session_state.results=[]
        st.session_state.schedule=[]
        st.session_state.quiz_version+=1
        if not st.session_state.quiz:st.warning("Тест құрастыруға жеткілікті толық сөйлемдер табылмады.")
    quiz=st.session_state.quiz
    if quiz:
        st.caption("Режим: "+st.session_state.mode)
        with st.form(f"quiz_{st.session_state.quiz_version}"):
            answers=[]
            for i,q in enumerate(quiz):
                st.markdown(f"**{i+1}. {q['question']}**")
                if q.get("kind")=="fill":
                    answers.append(st.text_input("Жауабыңыз",key=f"fill_{st.session_state.quiz_version}_{i}"))
                else:
                    answers.append(st.radio("Жауапты таңдаңыз",q["options"],index=None,key=f"opt_{st.session_state.quiz_version}_{i}"))
            submitted=st.form_submit_button("Жауаптарды тексеру",type="primary")
        if submitted:
            records=[]
            for q,a in zip(quiz,answers):
                expected=q["answer"] if q.get("kind")=="fill" else q["options"][q["answer_index"]]
                correct=str(a or "").strip().casefold()==str(expected).strip().casefold()
                records.append({"topic":q.get("topic","Жалпы"),"correct":correct,"expected":expected,"explanation":q.get("explanation","")})
            st.session_state.results=records
            st.session_state.schedule=[]
        if st.session_state.results:
            records=st.session_state.results
            st.progress(sum(r["correct"] for r in records)/len(records))
            st.success(f"Нәтиже: {sum(r['correct'] for r in records)}/{len(records)} ({sum(r['correct'] for r in records)/len(records):.0%})")
            for i,r in enumerate(records):
                st.write(f"{i+1}. {'✅' if r['correct'] else '❌'} Дұрыс жауап: {r['expected']}")
                if r["explanation"]:st.caption(r["explanation"])

with tab4:
    st.subheader("Жеке оқу жоспары")
    deadline=st.date_input("Емтихан күні",value=datetime.now(ZoneInfo("Asia/Almaty")).date()+timedelta(days=14),min_value=datetime.now(ZoneInfo("Asia/Almaty")).date())
    hours=st.slider("Күніне дайындалатын уақыт (сағат)",0.5,6.0,1.5,0.5)
    results=st.session_state.results
    weak=list(dict.fromkeys(r["topic"] for r in results if not r["correct"]))
    if results:
        c1,c2=st.columns(2)
        c1.metric("Дұрыс жауаптар",f"{sum(r['correct'] for r in results)}/{len(results)}")
        c2.metric("Қайталауды қажет ететін тақырыптар",len(weak))
        if weak:st.warning("Қайталау керек: "+", ".join(weak))
    else:st.info("Алдымен тест тапсырсаңыз, жоспар әлсіз тақырыптарды ескереді.")
    if st.button("Оқу жоспарын жасау",type="primary"):
        st.session_state.schedule=plan(deadline,hours,weak,st.session_state.topics)
    schedule=st.session_state.schedule
    if schedule:
            st.success(f"{len(schedule)} күнге арналған жеке жоспар дайын!")
            st.caption("Әлсіз тақырыптар бірінші кезекте қайталанады. Кестені CSV форматында сақтай аласыз.")
            st.dataframe(schedule,use_container_width=True,hide_index=True)
            csv="Күн,Тақырып,Тапсырма,Уақыт\n"+"\n".join(",".join('"'+str(row[k]).replace('"','""')+'"' for k in ["Күн","Тақырып","Тапсырма","Уақыт"]) for row in schedule)
            st.download_button("Жоспарды CSV ретінде жүктеу",csv.encode("utf-8-sig"),file_name="studymate_plan.csv",mime="text/csv")
            if (deadline-datetime.now(ZoneInfo("Asia/Almaty")).date()).days+1>45:st.caption("Прототипте алғашқы 45 күн көрсетіледі.")

st.divider()
st.caption("StudyMate Team · РПЗС 25-1 · Оқу жобасының прототипі. ЖИ нәтижелерін бастапқы материалмен салыстырып тексеріңіз.")
