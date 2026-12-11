CREATE FULLTEXT INDEX `memory_text` FOR (n:`Memory`) ON EACH [n.`text`] OPTIONS {indexConfig: {`fulltext.analyzer`: 'standard-no-stop-words',`fulltext.eventually_consistent`: false}};
CREATE CONSTRAINT `check_id` FOR (n:`Check`) REQUIRE (n.`id`) IS UNIQUE;
CREATE CONSTRAINT `evidence_id` FOR (n:`Evidence`) REQUIRE (n.`id`) IS UNIQUE;
CREATE CONSTRAINT `memory_id` FOR (n:`Memory`) REQUIRE (n.`id`) IS UNIQUE;
