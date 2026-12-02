pipeline {
    agent { label 'erp-ci-db' }
    options { disableConcurrentBuilds(); timeout(time: 60, unit: 'MINUTES'); skipDefaultCheckout(true) }
    parameters { booleanParam(name: 'CHECK_BASELINE', defaultValue: false, description: '구매 develop으로 DB 재기동 검사 자체를 검증') }
    triggers { cron('H/10 * * * *') }
    stages {
        stage('Find SQL changes') {
            steps {
                dir('infra') { checkout scm }
                script {
                    if (params.CHECK_BASELINE) {
                        dir('baseline') {
                            git branch: 'develop', credentialsId: 'erp-ci-reader', url: 'https://github.com/Hyundai-Autoever-4th-ERP/erp-procurement.git'
                            withEnv(['ERP_SERVICE=erp-procurement', 'CHECK_SQL_RESTART=true', 'BRANCH_NAME=develop']) {
                                sh 'sh ../infra/resources/erp/db-build.sh'
                            }
                        }
                    }
                }
                withCredentials([usernamePassword(credentialsId: 'erp-ci-reader', usernameVariable: 'GH_USER', passwordVariable: 'GH_PASSWORD')]) {
                    sh 'docker run --rm -i -e GH_PASSWORD python:3.13-alpine python - < infra/ci/list-sql-prs.py > open-prs'
                }
            }
        }
        stage('Restart on the same database') {
            steps {
                script {
                    def failures = []
                    for (String row : readFile('open-prs').readLines()) {
                        def fields = row.tokenize()
                        def repo = fields[0], number = fields[1], sha = fields[2], base = fields[3]
                        def stamp = "passed/$repo-$number-$sha-$base"
                        if (fileExists(stamp)) { continue }
                        try {
                            dir('source') {
                                deleteDir()
                                checkout scmGit(branches: [[name: sha]], userRemoteConfigs: [[credentialsId: 'erp-ci-reader', url: "https://github.com/Hyundai-Autoever-4th-ERP/${repo}.git"]])
                                withEnv(["ERP_SERVICE=$repo", "CHECK_SQL_RESTART=true", "BRANCH_NAME=pr", "EXPECTED_SHA=$sha"]) {
                                    sh 'test "$(git rev-parse HEAD)" = "$EXPECTED_SHA" && sh ../infra/resources/erp/db-build.sh'
                                }
                            }
                            writeFile file: stamp, text: "passed\n"
                        } catch (org.jenkinsci.plugins.workflow.steps.FlowInterruptedException interrupted) {
                            throw interrupted
                        } catch (Exception failure) {
                            failures.add("${repo}#${number}")
                            echo "SQL restart failed for ${repo}#${number}: ${failure.message}"
                        }
                    }
                    if (failures) { error("SQL restart failed: ${failures.join(', ')}") }
                }
            }
        }
    }
}
