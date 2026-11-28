const { PrismaClient } = require('@prisma/client');

const prisma = new PrismaClient();
const repositoryId = 'flagguard-sample';
const userId = 'flagguard-reviewer';

async function seed() {
  await prisma.$transaction(async (tx) => {
    await tx.user.create({
      data: {
        id: userId,
        name: 'Local reviewer',
        email: 'reviewer@example.test',
        image: `${process.env.NEXTAUTH_URL}/logo.svg`,
      },
    });
    await tx.session.create({
      data: {
        sessionToken: process.env.HEALTHCHECK_SESSION_TOKEN,
        userId,
        expires: new Date(Date.now() + 60 * 60 * 1000),
      },
    });
    for (const id of [repositoryId, repositoryId + '-control']) {
      await tx.repository.create({
        data: {
          id,
          userId,
          url: 'https://github.com/EddieHubCommunity/HealthCheck',
          owner: 'EddieHubCommunity',
          repo: 'HealthCheck',
          ignoreChecks: ['defaultBranch'],
          githubResponses: { create: { repo: {} } },
        },
      });
    }
  });
}

async function main() {
  if (process.argv[2] === 'seed') {
    await seed();
  } else if (process.argv[2] === 'reset') {
    await prisma.repository.update({
      where: { id: repositoryId },
      data: { ignoreChecks: ['defaultBranch'] },
    });
  } else if (process.argv[2] === 'read') {
    const control = (process.env.FLAGGUARD_JOURNEY_PATH || '').endsWith('/flagguard-sample-control');
    const repository = await prisma.repository.findUniqueOrThrow({
      where: { id: control ? repositoryId + '-control' : repositoryId },
    });
    console.log(JSON.stringify(repository.ignoreChecks));
  } else {
    throw new Error('Choose seed, reset, or read');
  }
}

main().finally(() => prisma.$disconnect()).catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
