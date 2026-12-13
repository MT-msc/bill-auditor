# Design of the Final Project

### Section 1 **User story:** 

When I was trying to figure out what should I build for this final project, I was thinking about what type of problems that I face in my everyday life. Since I really want to build an agent that can help me with my life style. One day I was using apple pay to pay my dinner take out, I saw my apple pay wallet and was starring at the bills and realized that some of my bills came from subscriptions but I forgot what was that subscription for. Therefore, I started to design this project as to help me organize my subscriptions and all my bills from bank and cards statements. This can reminds me where I give the money to for all my subscriptions and finds out if I can save some money from canceling any of them. Also, it can help me find if any transactions happened multiple times to keep my accounts safe. As someone with serval cards with multiple subscriptions, I want to build this agent to organize bills so that I can track where my money goes. 

### Section 2 **Design:** 

This agent works from uploading multiple pdfs or CVS forms of bill or card statements. If pdfs are uploaded, then it can also read the texts and extract them out before sending to the model. Then it will show the texts that are going to be sent to the AI with sensitive information blacked out. After manual approval, all informations are sent and the model starts to check the balance, every amount and data, or any failures. The model will match the merchant to organize the billds and detect subscriptions, price increases, duplicates, and anything looks suspicious. Next, the model writes the summary of those findings. You can also ask questions based on your bills and the Text2SQL agent will run on a read-only SQLite to write queries. Another function of this agent is that it can tells you where to cancel your subscriptions and helps you write a email draft if it is neccesary. This also needs human approval since it might be a error to cancel anything. So overall, it uses human-in-the-loop approval, offline eval suite, Text2SQL, named enity matching, and generating charts.

```mermaid
flowchart TD
    upload["Upload statements"] --> ok1{{"You approve what is sent"}}
    ok1 --> read["AI reads statements + groups merchants"]
    read --> find["Code finds the money leaks"]
    find --> results["Results"]
    results --> ask["Ask a question: AI writes SQL, shows a chart"]
    results --> ok2{{"You approve a cancellation"}}
    ok2 --> cancel["Where to cancel"]
```

### Section 3 **Evaluation:**

Since I do not have other people's statements, so I created a fake sample data (cards statements) to test on. There are several fake banks and each with 6 months of statements. There are also two layouts can be chosen. I added pdfs version since I realized most of us will get pdfs first for their statements, so it is easier to just upload that. For testing data, I created subscriptions, price differences, and all possible problems to test the modle. All the judge behavior were done by code, and it read all the balance to make sure they match correctly. Also checked the leaks, answering query questions, and cancellation function. The results showed that all pdfs were read correctly and all checks were precise.

### Section 4 **Token cost:** 

On the token cost, since I am using gpt-5.4-mini model with OpenAI API key, so a typical session with my made up fake data is around $0.06. With my real statements (22 pdfs), it costs about $0.25. For one question asked, it costs about $0.0002, and one cancellation process costs around $0.001

### Section 5 **Metrics:** 

First I would track the reading quality of the model, which is how much of the statements were read on the first try. Then I would track the quality of the findings, wether the found subscription is a true subscription. Third I would track the privacy issue that wether those sensitive informations were added to the blacked-out list. I could also pay attention to the cost and speed of the model, and also the quality of the SQL agent. Final thing to track is to make sure that metrics never hold transaction data. 

### Section 6 **Risks:** 

What you were least sure would work, and how it turned out.

First thing was how the model read the pdfs, becuase when I used my real data, it only worked with half of the pdfs on the first try. I fixed the sign rules in the prompt and fixed the code with the balance rule. But the generated samples did not catch all of these.

Second thing was the privacy. I need to make sure all sensitive data on the statement should be blacked-out. When I used my own data, the model did not catch my name and address informations, so I changed my code to make sure to spot those information.
