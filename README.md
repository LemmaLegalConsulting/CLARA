# CLARA · Cleveland Legal Aid Research Assistant

CLARA is a litigation drafting and research tool that gives attorneys easy access to the tools that they need to do their work quickly and at scale. It's a [litigation harness](#what-is-a-litigation-harness), like Claude Code for legal aid. When you use AI, the model can draw on clauses from your office's templates and local law, then help revise a draft when a check turns up a problem.

CLARA is free and open source under the [MIT License](LICENSE). Legal aid programs can [run their own copy](#run-clara-or-adapt-it-for-your-office), [adapt it to another state or practice area](#use-clara-in-another-state-or-practice-area), or get help with either from [Lemma Legal](https://lemmalegal.com/).

**AI is optional.** You can research, draft, and check a filing without it. When you do use AI, your program chooses the models. You choose the materials, review the sources, and decide what to file. [AI privacy and control](#ai-privacy-and-control)

## What can I do with CLARA?

CLARA grew out of eviction defense in Cleveland. Even if you use Harvey, Legora, Westlaw, or Lexis, some of the material you need for a hearing lives in your own office. CLARA lets you search the housing court orders your colleagues have collected and draft from the forms they use in that court.

- [Research a damages request](#research-what-a-local-court-has-done) using the Cleveland treatise and unreported local decisions to see what judges awarded on similar facts.
- [Triage a case and check the facts](#work-from-the-case-file) against intake notes, rent ledgers, and receipts before putting them in a pleading.
- [Prepare an answer from an office template](#prepare-the-same-answer-with-or-without-ai) by filling the fields yourself or asking AI to draft a paragraph from the facts you select.
- [Collect missing receipts through WorkFlowDocs](#get-the-missing-receipts-with-workflowdocs) if your office uses the separate subscription and connects it to LegalServer.
- [Write a client advice letter](#give-the-client-something-to-take-home) by picking the sections that explain this client's next steps.
- [Check a filing before it goes to court](#validate-the-draft-before-filing) for unfinished fields, missing sections, and claims that need evidence.
- [Track AI use during attorney review](#track-ai-use-during-attorney-review) to see what the model wrote, even after someone edits the draft.
- [Stress-test a brief in the Argument Gym](#test-a-brief-in-the-argument-gym) to see how opposing counsel might challenge it and whether a revision answers the objection.

## Research what a local court has done

*How much in damages should I request for a tenant who went without heat for three months in winter?* In **Research → Ask a question**, ask for comparable decisions and how each court calculated the award. **Auto sources** uses words in your question to decide where to look. Ask for “Cleveland decisions” and CLARA searches case law as well as local ordinances and court rules. Pick **Cases only** if you just want decisions. By default, **AI answer** summarizes the passages it finds with numbered citations. Turn it off to read the matches yourself.

Your office can load **local unreported decisions**, including scanned housing court orders. In *Gill v. Zipkin & Associates*, the tenants' windows let in the cold. Here an attorney asks how much the court awarded as the weather worsened.

![CLARA's answer cites Gill and gives the rent reductions for October, November, and December 1978 as 10%, 20%, and 20%. Citation 1 follows the figures.](docs/images/attorney-workflow/research-cited-answer.png)

### How CLARA finds the passage behind an answer

CLARA keeps statutes, ordinances, and court rules as searchable text, organized by section. A search can match a heading or words in the rule itself. For cases, CLARA searches both the opinion text and short summaries of the facts, issues, and what the court decided. In *Gill*, the case summary lists the percentage awarded for each month.

With **AI answer** on, the model gets the matching excerpts and their citations. Click the **1** after the percentages to see the excerpt it used. **View full source** opens the rule section or the original case PDF. On page 4 of *Gill*, you can read why the judge awarded more in November and check how closely the window defects compare with your client’s loss of heat. [Read page 4 of the court’s order](https://lasclev.org/wp-content/uploads/78-LLT-88.pdf#page=4)

![The open citation names Gill v. Zipkin & Associates and the Cleveland Heights Municipal Court, shows the monthly percentages, and offers View full source.](docs/images/attorney-workflow/research-citation-popup.png)

For help proving rental value, open Peter M. Iskin's *Ohio Eviction and Landlord-Tenant Law*, edited and published by The Legal Aid Society of Cleveland. When your office adds its authorized copy, you can search by topic and open the relevant page. In the sixth edition, PDF page 460 discusses what a tenant can say about rental value. Follow the citations there to read the decisions behind that advice. [See the table of contents or order the sixth edition from Cleveland Legal Aid](https://lasclev.org/landlordtenantbook/)

To find the orders yourself, open **Search the corpus**. Search the text without AI, narrow by court or county, and open the original decision. If your office enables public web search, you can separately look up a general topic or statute or rule citation. The Argument Gym can also look up supported citations after reviewing a brief. Open the original public source to verify it. [How to choose sources and follow up on the web](docs/LOCAL_RESEARCH.md)

## Work from the case file

At intake, **Triage** helps you assess a case against your office's criteria. If you're preparing an answer, open the case notes and documents. Here the tenant describes a $450 money order and a separate $300 payment. Look for both payments in the ledger and ask the tenant for the receipts.

![Case notes list the two disputed payments and the dates the tenant reported a leak. The Documents tab holds the files to compare with her account.](docs/images/attorney-workflow/case-notes.png)

## Prepare the same answer with or without AI

**Without AI**, choose *Answer and Counterclaims* in **Fill template**. CLARA fills the fields it recognizes from the case. Type what you know and preview the form. Here the tenant's name is in place, and the court case number is still a highlighted blank you can finish in Word.

![The no-AI preview of Answer and Counterclaims shows Elena's name, the Cleveland court, and highlighted blanks for the plaintiff and court case number.](docs/images/attorney-workflow/template-without-ai.png)

**With AI**, choose the same template in **Draft**, review the plan, and select the facts the model may use. Here the model drafted a paragraph from a sample intake note. It says the tenant *reports* that her payments are missing from the ledger. You can edit the paragraph, ask for a revision to that section, and review its history before exporting. [See the paragraph in the draft editor](docs/images/attorney-workflow/draft-answer.png)

![The AI-drafted Facts section says the tenant reports a missing $450 money order in March and a $300 payment in April.](docs/images/attorney-workflow/template-with-ai.png)

### Get the missing receipts with WorkFlowDocs

WorkFlowDocs is a separate, optional subscription from Lemma Legal. From the tenant's LegalServer case, use WorkFlowDocs to send her a link to upload her receipts. If your office has set up WorkFlowDocs to send uploads to LegalServer, the receipts appear in the case file. Open them in CLARA to check the payment dates against the ledger. If you need a signature later, attach the exported document to a WorkFlowDocs signature request. [WorkFlowDocs guide for advocates](https://workflowdocs.com/docs/advocate-guide/)

If your office already has WorkFlowDocs Word templates, CLARA recognizes common fields such as the client's name. **Fill template** shows where each answer came from and asks for missing details. [Supported template fields](content/template-field-maps/README.md)

## Give the client something to take home

After a call about a leaking ceiling, you might send just the sections on keeping repair records and preparing for the hearing. In **Advice letter**, pick from sections your office has written or ask AI to suggest some. Look for passages marked “needs review” as you edit. Check the reading level and your contact details before downloading it on office letterhead.

![The advice letter picker offers sections on repair records and hearing preparation. The hearing section carries a “needs review” flag.](docs/images/attorney-workflow/advice-letter.png)

## Validate the draft before filing

Run **Validate** to catch unfinished fields, missing sections, and claims that need support. In this example, the case number is missing from both the draft and the exported Word file. CLARA points to the blank and asks you to fill it in. You can download a copy for review while the error is still open. Correct the draft and recheck the version you intend to file.

![A blocking validation error identifies the missing Court Case Number field in the Word output and asks the attorney to fill it in.](docs/images/attorney-workflow/validation.png)

The Argument Gym reports a court formatting error only if your office has checked the rule against the court's published requirements. A rule still awaiting that check can trigger a warning. If CLARA can't count the pages in a Word file, it marks the page count as unmeasured.

## Track AI use during attorney review

Suppose a colleague hands you an answer and asks you to review the rent-payment paragraph. Open that section's history to see what the model wrote and compare it with the current wording. CLARA keeps the earlier AI version when an attorney edits the section. Each AI version lists its sources and any saved instructions for revising the passage.

**Export draft to Word** marks the file “DO NOT FILE” and includes the AI drafting history in its document properties. After checking the saved facts and citations, choose **Review and export…** to save any edits and download a Word file with a review ID. CLARA keeps the drafting history internally. If you also save the reviewed document to LegalServer, CLARA sends the reviewed file and a separate audit note. [What CLARA records in Word and LegalServer](docs/DEVELOPER_GUIDE.md#saving-work-back-to-legalserver)

## Test a brief in the Argument Gym

Suppose your brief says the tenant paid in full. Which exhibit shows that? Choose **Stress test** in the editor or upload a brief you wrote elsewhere. Select the case materials and checks you want. An AI opponent challenges the argument, a separate AI judge weighs the objections, and a coach suggests ways to respond.

![An Argument Gym finding quotes the brief's request for dismissal, suggests narrowing or supporting it, and offers Addressed and Dismiss controls.](docs/images/attorney-workflow/argument-gym.png)

The finding shown here came from a check that runs without AI. Open a finding to read the passage and inspect its sources. You can dismiss the challenge, mark it addressed, or apply a revision yourself. The report shows which checks found nothing, which you turned off, and which lacked the material to run. [More about the Argument Gym](docs/ARGUMENT_GYM.md)

Quinten Steenhuis, Marc Lauritsen, and Hannes Westermann describe how they built and tested the Gym in their 2026 paper, [The Argument Gym: A Test-Driven Pattern for Iterative LLM-Assisted Litigation Drafting](https://ebooks.iospress.nl/doi/10.3233/FAIA261435).

## AI privacy and control

Each legal aid program decides whether to connect CLARA to an AI service, which compatible provider to use, and which models to make available. For example, your administrator can choose one model for drafting and another for suggesting next steps in a case. [Model configuration](docs/DEVELOPER_GUIDE.md#integration-configuration)

The Legal Aid Society of Cleveland is prototyping CLARA in a secure, enterprise Microsoft Azure environment. The Society does not allow the provider to use what staff send to the model, or what the model writes back, to train its underlying AI models. If your program runs its own copy, your provider's data terms apply. [Microsoft's data privacy terms for models sold by Azure](https://learn.microsoft.com/en-us/azure/foundry/responsible-ai/openai/data-privacy)

Your program can also turn off web search. When the Argument Gym searches the web on Azure, it sends a legal question to Bing, outside the Azure model service. The Gym builds its question from a recognized public citation and shows you exactly what it sent. You can turn that check off for an individual brief.

## Use CLARA in another state or practice area

CLARA's drafting and review tools work across practice areas. The Cleveland examples use housing law because that's where the project started. A Massachusetts unemployment attorney could use the same tools to draft an appeal from an office template, check the facts against the denial notice, and test the argument before a hearing.

For that appeal, the office would add its Word template, the state’s unemployment law, and decisions its attorneys cite. A large language model (LLM) can help prepare a whole collection for import. For hundreds of scanned decisions, for example, it can read the searchable text and pull out the court, date, and citations. For statutes or local ordinances, it can help staff compile a list of sections and their official sources. CLARA’s import tools load the published text. Staff can check a citation against the original opinion, code section, or city record. [Import a case collection](docs/CASELAW_INGESTION.md) · [Add local ordinances](docs/LOCAL_ORDINANCES.md)

For a new state, set the office’s default research jurisdiction and add the new collections to the list attorneys can search. Several built-in choices, including the Ohio codes and the Cleveland treatise, are specific to the prototype. Try a question from a past appeal and check whether CLARA finds the decision you would cite. [How to maintain templates and legal sources](content/README.md)

## Run CLARA or adapt it for your office

- [Set up CLARA locally and enable demo cases](docs/DEVELOPER_GUIDE.md#first-time-setup)
- [Connect LegalServer, SharePoint, or a model provider](docs/DEVELOPER_GUIDE.md#integration-configuration)
- [Maintain your office's templates, sources, and review rules](content/README.md)
- [Review deployment and access requirements](docs/DEVELOPER_GUIDE.md#security-deployment-requirements)
- [Update an existing development app](docs/DEV_REDEPLOYMENT.md)
- [Check LegalServer cutover readiness and plan rollback](docs/LEGALSERVER_CUTOVER.md)

## What is a litigation harness?

The harness connects the model to the case record and lets you choose which checks to run. If a check turns up a problem, you can use the finding to plan an edit to that passage. You decide which facts the model may use, which changes to apply, and when to run the checks again.

Take the sentence “the tenant paid March rent.” Your office's template supplies the wording. The intake note records what the tenant recalls. The money order shows the amount and date. Does it also show who received it? A local decision can help you argue what follows if you can prove payment.

```mermaid
flowchart TD
    T["Office template clause"] --> D["Draft a section, with or without AI"]
    R["Case note, ledger, money order"] --> D
    L["Treatise, local decisions, and rules"] --> D
    D --> V["Read the claim alongside its sources"]
```

When you upload a brief, CLARA separates the argument from the exhibits and identifies the passages where you state facts or cite authority. Some checks have a definite answer, such as whether the motion and affidavit give the same case number. Others take legal judgment. A citation can be accurate even when the rule doesn't cover this building. The Gym can flag that gap and point to the passage you need to reconsider.

```mermaid
flowchart TD
    D["First draft"] --> C["Run the selected checks"]
    C --> Q{"Does a finding need a change?"}
    Q -->|Yes| P["Plan a fix for the passage"]
    P --> A["Attorney edits or applies the proposed revision"]
    A --> C
    Q -->|No| F["Attorney reviews the filing for export"]
```

If a test finds that the brief claims payment in full but the record supports only March, you can ask for a narrower paragraph or add the missing receipts. Run the check on that version. If a check raises an objection you marked as addressed, the Gym reopens it.
