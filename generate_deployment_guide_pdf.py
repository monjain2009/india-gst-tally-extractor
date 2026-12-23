from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, KeepTogether, HRFlowable
from reportlab.lib.units import inch

def create_guide_pdf(filename="GitHub_Push_and_Render_Deployment_Guide.pdf"):
    doc = SimpleDocTemplate(
        filename,
        pagesize=letter,
        rightMargin=0.5 * inch,
        leftMargin=0.5 * inch,
        topMargin=0.5 * inch,
        bottomMargin=0.5 * inch
    )
    
    styles = getSampleStyleSheet()
    
    # Custom styles
    title_style = ParagraphStyle(
        'DocTitle',
        parent=styles['Heading1'],
        fontName='Helvetica-Bold',
        fontSize=20,
        leading=24,
        textColor=colors.HexColor('#0F172A'),
        spaceAfter=4
    )
    
    subtitle_style = ParagraphStyle(
        'DocSubTitle',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=10,
        leading=14,
        textColor=colors.HexColor('#475569'),
        spaceAfter=12
    )

    h1_style = ParagraphStyle(
        'Heading1_Custom',
        parent=styles['Heading2'],
        fontName='Helvetica-Bold',
        fontSize=13,
        leading=16,
        textColor=colors.HexColor('#1E293B'),
        spaceBefore=10,
        spaceAfter=6
    )

    body_style = ParagraphStyle(
        'Body_Custom',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=9.5,
        leading=13.5,
        textColor=colors.HexColor('#334155'),
        spaceAfter=6
    )

    code_style = ParagraphStyle(
        'Code_Custom',
        parent=styles['Code'],
        fontName='Courier',
        fontSize=8.5,
        leading=11,
        textColor=colors.HexColor('#0F172A'),
        backColor=colors.HexColor('#F1F5F9'),
        borderColor=colors.HexColor('#CBD5E1'),
        borderWidth=0.5,
        borderPadding=6,
        spaceBefore=4,
        spaceAfter=6,
        borderRadius=4
    )

    tip_style = ParagraphStyle(
        'Tip_Custom',
        parent=styles['Normal'],
        fontName='Helvetica-Oblique',
        fontSize=9,
        leading=12.5,
        textColor=colors.HexColor('#0369A1'),
        backColor=colors.HexColor('#F0F9FF'),
        borderColor=colors.HexColor('#BAE6FD'),
        borderWidth=0.5,
        borderPadding=6,
        spaceBefore=4,
        spaceAfter=6,
        borderRadius=4
    )

    story = []

    # Title Banner
    story.append(Paragraph("India GST Extractor — Deployment Guide", title_style))
    story.append(Paragraph("Step-by-Step Guide: Pushing Code to GitHub & Deploying Live on Render over HTTPS", subtitle_style))
    story.append(HRFlowable(width="100%", thickness=1, color=colors.HexColor('#E2E8F0'), spaceAfter=10))

    # Section 1
    story.append(Paragraph("Step 1: Prepare Local Code & Ignore Heavy Files", h1_style))
    story.append(Paragraph("Before committing code to Git, ensure virtual environments and sensitive local files are ignored by creating a <b>.gitignore</b> file in your project root:", body_style))
    
    gitignore_code = (
        "# .gitignore\n"
        ".venv/\n"
        "__pycache__/\n"
        ".pytest_cache/\n"
        "certs/\n"
        "*.pptx"
    )
    story.append(Paragraph(gitignore_code.replace('\n', '<br/>'), code_style))

    # Section 2
    story.append(Paragraph("Step 2: Commit Code & Push to GitHub", h1_style))
    story.append(Paragraph("Run the following commands in PowerShell from your project directory (<code>C:\\Users\\Monika\\Downloads\\Upworkfiver</code>):", body_style))

    cmd_step2 = (
        "<b>1. Stage and commit all project files:</b><br/>"
        "git add .<br/>"
        "git commit -m \"Initial commit: India GST Invoice & Tally Extractor\"<br/><br/>"
        "<b>2. Create an empty repo on GitHub:</b><br/>"
        "Go to <u>https://github.com/new</u>, name it (e.g. <i>india-gst-tally-extractor</i>), keep it empty (no README).<br/><br/>"
        "<b>3. Connect local repo and push:</b><br/>"
        "git remote add origin https://github.com/YOUR_USERNAME/india-gst-tally-extractor.git<br/>"
        "git push -u origin main"
    )
    story.append(Paragraph(cmd_step2, code_style))

    # Section 3: Troubleshooting Common Errors
    story.append(Paragraph("Step 3: Troubleshooting Common Git Errors", h1_style))
    
    err1 = (
        "<b>Issue: 'fatal: not a git repository'</b><br/>"
        "<b>Fix:</b> You are in the wrong directory. Run <code>cd C:\\Users\\Monika\\Downloads\\Upworkfiver</code> first."
    )
    story.append(Paragraph(err1, body_style))

    err2 = (
        "<b>Issue: 'error: remote origin already exists'</b><br/>"
        "<b>Fix:</b> Update the existing remote URL:<br/>"
        "<code>git remote set-url origin https://github.com/YOUR_USERNAME/india-gst-tally-extractor.git</code>"
    )
    story.append(Paragraph(err2, body_style))

    err3 = (
        "<b>Issue: 'error: failed to push some refs (updates were rejected)'</b><br/>"
        "<b>Fix:</b> GitHub repo was created with an auto-generated file. Merge or force push:<br/>"
        "<code>git pull origin main --allow-unrelated-histories</code><br/>"
        "<code>git push -u origin main</code>"
    )
    story.append(Paragraph(err3, body_style))

    # Section 4: Render Deployment
    story.append(Paragraph("Step 4: Deploying Live Web Service on Render (Free SSL)", h1_style))
    story.append(Paragraph("Follow these exact steps on Render (<b>https://dashboard.render.com</b>):", body_style))

    render_steps = (
        "<b>1. Sign in:</b> Go to Render Dashboard and log in with your GitHub account.<br/>"
        "<b>2. Create Web Service:</b> Click <b>New +</b> &rarr; <b>Web Service</b>.<br/>"
        "<b>3. Connect Repository:</b> Choose <code>monjain2009/india-gst-tally-extractor</code>.<br/>"
        "<b>4. Configure Settings:</b><br/>"
        "&nbsp;&nbsp;&bull; <b>Language / Runtime:</b> <code>Python 3</code><br/>"
        "&nbsp;&nbsp;&bull; <b>Build Command:</b> <code>pip install -r requirements.txt</code><br/>"
        "&nbsp;&nbsp;&bull; <b>Start Command:</b> <code>uvicorn app.main:app --host 0.0.0.0 --port $PORT --workers 1 --proxy-headers</code><br/>"
        "&nbsp;&nbsp;&bull; <b>Instance Type:</b> <code>Free</code> ($0/mo)<br/>"
        "<b>5. Add Environment Variables (Click 'Add from .env'):</b><br/>"
        "<code>SECURE_COOKIE=true</code><br/>"
        "<code>PYTHON_VERSION=3.10.12</code><br/>"
        "<code>SESSION_TTL_MINUTES=15</code><br/>"
        "<code>DEMO_CLIENT_EMAIL=demo@ca-firm.local</code><br/>"
        "<code>DEMO_CLIENT_PASSWORD=IndiaGST@2026</code><br/>"
        "<code>DEMO_CLIENT_NAME=India GST & Tally Extractor</code><br/>"
        "<b>6. Deploy:</b> Click <b>Create Web Service</b>."
    )
    story.append(Paragraph(render_steps, code_style))

    story.append(Paragraph("<b>Result:</b> Render builds the application, provisions an SSL certificate automatically, and gives you a live HTTPS URL (e.g., <code>https://india-gst-tally-extractor.onrender.com</code>).", tip_style))

    # Build PDF
    doc.build(story)
    print("PDF successfully generated!")

if __name__ == "__main__":
    create_guide_pdf()
